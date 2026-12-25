"""Durable Outbox claiming, confirmation, retry, and retention."""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import delete, func, literal_column, select, tuple_, update
from sqlalchemy.orm import Session, sessionmaker

from backend.video_summary.infrastructure.persistence.models import OutboxEvent


@dataclass(frozen=True)
class ClaimedOutboxEvent:
    id: str
    workspace_id: str
    claim_token: str
    event_type: str
    aggregate_type: str
    aggregate_id: str
    payload: dict[str, object]
    attempt_count: int


@dataclass(frozen=True)
class OutboxRetryPolicy:
    """Bounded exponential retry policy shared by all SQL Outbox workers."""

    max_attempts: int = 5
    initial_delay_seconds: int = 5
    max_delay_seconds: int = 300

    def __post_init__(self) -> None:
        if self.max_attempts < 1:
            raise ValueError("max_attempts must be positive.")
        if self.initial_delay_seconds < 1 or self.max_delay_seconds < self.initial_delay_seconds:
            raise ValueError("retry delays must be positive and max_delay_seconds must not be smaller than initial_delay_seconds.")

    def retry_delay(self, failed_attempt_count: int) -> timedelta:
        if failed_attempt_count < 1:
            raise ValueError("failed_attempt_count must be positive.")
        seconds = min(self.initial_delay_seconds * (2 ** (failed_attempt_count - 1)), self.max_delay_seconds)
        return timedelta(seconds=seconds)


class SqlOutboxRepository:
    """MySQL outbox with lease ownership, explicit confirmation, and cleanup."""

    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._sessions = session_factory

    def claim_batch(
        self,
        *,
        workspace_id: str | None,
        worker_id: str,
        lease_seconds: int,
        max_attempts: int,
        limit: int = 25,
    ) -> list[ClaimedOutboxEvent]:
        if (workspace_id is not None and not workspace_id.strip()) or not worker_id.strip() or lease_seconds < 1 or max_attempts < 1 or limit < 1:
            raise ValueError("workspace_id, worker_id, and positive lease_seconds, max_attempts, and limit are required.")
        with self._sessions.begin() as session:
            # 领取语句内嵌数据库时钟：可用时间与租约过期判断共用同一语句的 now()，
            # 空闲轮询由 2 条语句（单独取时钟 + 领取）降为 1 条。
            rows = session.execute(
                select(OutboxEvent, func.now())
                .where(
                    (OutboxEvent.workspace_id == workspace_id) if workspace_id is not None else True,
                    OutboxEvent.delivered_at.is_(None),
                    OutboxEvent.dead_lettered_at.is_(None),
                    OutboxEvent.attempt_count < max_attempts,
                    OutboxEvent.available_at <= func.now(),
                    (
                        OutboxEvent.claimed_at.is_(None)
                        | (
                            OutboxEvent.claimed_at
                            < func.timestampadd(literal_column("SECOND"), -lease_seconds, func.now())
                        )
                    ),
                )
                .order_by(OutboxEvent.occurred_at, OutboxEvent.id)
                .with_for_update(skip_locked=True)
                .limit(limit)
            ).all()
            claimed: list[ClaimedOutboxEvent] = []
            for event, now in rows:
                token = secrets.token_urlsafe(32)
                event.claimed_at = now
                event.claim_token = token
                claimed.append(
                    ClaimedOutboxEvent(
                        id=event.id,
                        workspace_id=event.workspace_id,
                        claim_token=token,
                        event_type=event.event_type,
                        aggregate_type=event.aggregate_type,
                        aggregate_id=event.aggregate_id,
                        payload=dict(event.payload),
                        attempt_count=event.attempt_count,
                    )
                )
            return claimed

    def confirm_delivered(self, event: ClaimedOutboxEvent) -> None:
        self.confirm_delivered_batch([event])

    def confirm_delivered_batch(self, events: list[ClaimedOutboxEvent]) -> None:
        # 条件更新同时完成租约校验与状态写入，省去先读后写与单独的时钟查询；
        # 同一批领取的事件合并成一条 UPDATE，任一租约失效则整批回滚等待重投。
        if not events:
            return
        with self._sessions.begin() as session:
            changed = session.execute(
                update(OutboxEvent)
                .where(
                    tuple_(OutboxEvent.id, OutboxEvent.claim_token).in_(
                        [(event.id, event.claim_token) for event in events]
                    ),
                    OutboxEvent.delivered_at.is_(None),
                )
                .values(delivered_at=func.now(), claimed_at=None, claim_token=None)
            ).rowcount
            if changed != len(events):
                raise RuntimeError("Outbox event lease is no longer valid.")

    def release_failed(
        self,
        event: ClaimedOutboxEvent,
        *,
        failure_detail: str,
        retry_policy: OutboxRetryPolicy,
    ) -> bool:
        """Release a failed event, returning whether it became a dead letter."""

        if not failure_detail.strip():
            raise ValueError("failure_detail is required.")
        with self._sessions.begin() as session:
            # 租约行读取同时带回数据库时钟，重试时间与死信时间直接使用该值。
            row = session.execute(
                select(OutboxEvent, func.now())
                .where(OutboxEvent.id == event.id, OutboxEvent.claim_token == event.claim_token)
                .with_for_update()
            ).first()
            if row is None or row[0].delivered_at is not None:
                raise RuntimeError("Outbox event lease is no longer valid.")
            stored, now = row[0], row[1]
            stored.attempt_count += 1
            stored.last_error = failure_detail
            stored.claimed_at = None
            stored.claim_token = None
            if stored.attempt_count >= retry_policy.max_attempts:
                stored.dead_lettered_at = now
                return True
            stored.available_at = now + retry_policy.retry_delay(stored.attempt_count)
            return False

    def purge_delivered(self, *, retention: timedelta) -> int:
        if retention <= timedelta(0):
            raise ValueError("retention must be positive.")
        with self._sessions.begin() as session:
            # 保留期截止时间由删除语句内的数据库时钟直接计算，不再单独查询 now()。
            result = session.execute(
                delete(OutboxEvent).where(
                    OutboxEvent.delivered_at.is_not(None),
                    OutboxEvent.delivered_at
                    < func.timestampadd(
                        literal_column("MICROSECOND"), -int(retention.total_seconds() * 1_000_000), func.now()
                    ),
                )
            )
            return int(result.rowcount or 0)
