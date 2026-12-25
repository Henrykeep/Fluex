"""Durable MySQL job ownership, progress and cancellation."""

from __future__ import annotations
from contextlib import nullcontext

import secrets
import hashlib
import logging
from dataclasses import dataclass, asdict, replace
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import and_, delete, func, or_, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from backend.video_summary.infrastructure.persistence.control_plane_repository import (
    ControlPlaneConflictError,
    SqlControlPlaneRepository,
    SubmittedJob,
)
from backend.core.ids import new_ulid
from backend.core.quota import QuotaGuard, QuotaReservation, UsageEstimate, UsageMeter, UsageRecord
from backend.core.context import WorkspaceContext
from backend.core.request_context import get_workspace_context
from backend.video_summary.infrastructure.persistence.models import Job, JobAttempt, JobEvent, Workspace, Video, Series, VideoContentState, IdempotencyKey, OutboxEvent
from backend.core.preferences import current_preferences
from backend.shared.llm.usage import MySqlLlmUsageStore, LlmUsageTotals
from backend.video_summary.infrastructure.persistence.execution_context import JobLeaseLostError, require_execution_lease
from backend.video_summary.infrastructure.persistence.job_queue import estimate_seconds


_ACTIVE_JOB_STATUSES = ("queued", "retrying", "running", "cancelling", "waiting_children")


@dataclass(frozen=True)
class JobSnapshot:
    id: str
    workspace_id: str
    parent_job_id: str | None
    resource_type: str
    resource_id: str
    operation: str
    status: str
    attempt_count: int
    max_attempts: int
    cancel_requested: bool
    failure_code: str | None
    failure_detail: str | None
    result_content_version: int | None
    started_at: datetime | None
    finished_at: datetime | None
    actor_id: str | None = None
    created_at: datetime | None = None
    accounting_status: str = "none"


@dataclass(frozen=True)
class ClaimedJob:
    id: str
    workspace_id: str
    resource_type: str
    resource_id: str
    operation: str
    request_payload: dict[str, Any]
    attempt_no: int
    worker_id: str
    lease_token: str
    lease_expires_at: datetime
    # 领取时一并带回父任务标识，完成收尾无需再读一次任务快照。
    parent_job_id: str | None = None


@dataclass(frozen=True)
class JobEventSnapshot:
    sequence: int
    status: str
    stage: str
    progress: float | None
    detail: str | None
    occurred_at: datetime
    started_at: datetime | None


@dataclass(frozen=True)
class IndexRefreshPlan:
    revision: int
    generation: str | None
    changes: tuple[dict[str, Any], ...]
    completed_revision: int


# Series operations that read every video's summary once, rather than processing videos one by one.
SERIES_WIDE_OPERATIONS = frozenset({"generate_series_mindmap", "generate_series_study_plan"})


class SqlJobRepository:
    """MySQL-backed job protocol used by both local and cloud worker hosts."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        *,
        quota_guard: QuotaGuard | None = None,
        usage_meter: UsageMeter | None = None,
        token_estimate=None,
        multimodal_estimate=None,
        queue_policy=None,
        usage_estimator=None,
        artifact_token_estimate=None,
    ) -> None:
        self._session_factory = session_factory
        self._control = SqlControlPlaneRepository(session_factory)
        self._quota_guard = quota_guard
        self._usage_meter = usage_meter
        self._token_estimate = token_estimate
        self._multimodal_estimate = multimodal_estimate
        self._queue_policy = queue_policy
        self._usage_estimator = usage_estimator
        self._artifact_token_estimate = artifact_token_estimate

    def submit(
        self,
        *,
        workspace_id: str,
        resource_type: str,
        resource_id: str,
        operation: str,
        request_payload: dict[str, Any],
        active_key: str,
        idempotency_scope_id: str | None,
        idempotency_key: str | None,
        parent_job_id: str | None = None,
        prepaid_reservation: QuotaReservation | None = None,
    ) -> SubmittedJob:
        context = get_workspace_context()
        reservation = prepaid_reservation
        payload = dict(request_payload)
        operation_id = new_ulid()
        for internal in ("_quota_reservation", "_execution_context", "_user_preferences", "_usage_estimate"):
            payload.pop(internal, None)
        if context is not None:
            payload["_execution_context"] = {"actor_id": context.actor_id, "request_id": context.request_id}
            if context.workspace_id != workspace_id:
                raise ValueError("request WorkspaceContext does not own the submitted Job.")
            preferences = current_preferences()
            if preferences is not None:
                payload["_user_preferences"] = preferences
            if idempotency_scope_id is not None:
                idempotency_scope_id = hashlib.sha256((idempotency_scope_id + ":" + context.actor_id).encode()).hexdigest()
                with self._session_factory.begin() as session:
                    from backend.video_summary.infrastructure.persistence.control_plane_repository import _request_hash
                    existing = self._control._find_idempotent_job(session, scope_id=idempotency_scope_id, key=idempotency_key, request_hash=_request_hash(payload))
                    if existing is not None:
                        return existing
            active = self.active_for_resource(workspace_id=workspace_id, resource_id=resource_id, operation=operation)
            if active is not None:
                return SubmittedJob(id=active.id, created=False, status=active.status)
            estimate = self.estimate_usage(
                context,
                resource_type,
                resource_id,
                operation_id,
                processing_mode=payload.get("processing_mode"),
                video_ids=payload.get('video_ids'),
                operation=operation,
            )
            if payload.get("manual_transcript") is not None:
                from dataclasses import replace
                estimate = replace(estimate, transcript_available=True)
            payload["_usage_estimate"] = asdict(estimate)
            if self._quota_guard is not None and parent_job_id is None:
                if reservation is None:
                    reservation = self._quota_guard.reserve_job(context,operation,estimate,idempotency_key or estimate.operation_id)
                payload["_quota_reservation"] = {
                    "id": reservation.id,
                    "workspace_id": context.workspace_id,
                    "actor_id": context.actor_id,
                    "request_id": context.request_id,
                }
        try:
            admission = self._queue_policy.admit(
                actor_id=context.actor_id,
                units=max(1, estimate.units) if operation == "generate_series_batch" else 1,
                duration_seconds=estimate_seconds(payload["_usage_estimate"]) if "_usage_estimate" in payload else 0.0,
            ) if self._queue_policy is not None and context is not None and parent_job_id is None and resource_type in {"video", "series"} else nullcontext()
            with admission:
                submitted = self._control.submit_job(
                    job_id=operation_id,
                    workspace_id=workspace_id,
                    resource_type=resource_type,
                    resource_id=resource_id,
                    operation=operation,
                    request_payload=payload,
                    active_key=active_key,
                    idempotency_scope_id=idempotency_scope_id,
                    idempotency_key=idempotency_key,
                    parent_job_id=parent_job_id,
                )
        except Exception:
            self._release_reservation(reservation, "job submission failed")
            raise
        if not submitted.created:
            self._release_reservation(reservation, "existing job reused")
        return submitted

    def submit_series_children(
        self,
        *,
        parent_claim: ClaimedJob,
        children: list[tuple[str, str, dict[str, Any]]],
    ) -> list[SubmittedJob]:
        """一次事务内提交系列批量的全部视频子任务。

        与逐任务调用 ``submit`` 语义一致：幂等键命中返回既有任务、已有活跃任务跳过、
        每个子任务携带相同的用量估算与执行上下文；但幂等读取、活跃任务读取、
        用量读取与三张表的写入都按批完成，语句数不再随视频数线性增长。
        """
        if not children:
            return []
        context = get_workspace_context()
        if context is None:
            # 工作线程之外（如直接调用）沿用逐任务提交的旧行为。
            return [self._submit_series_child(parent_claim, child) for child in children]
        parent_id = parent_claim.id
        workspace_id = parent_claim.workspace_id
        if context.workspace_id != workspace_id:
            raise ValueError("request WorkspaceContext does not own the submitted Job.")
        from backend.video_summary.infrastructure.persistence.control_plane_repository import _request_hash
        scope_id = hashlib.sha256((parent_id + ":" + context.actor_id).encode()).hexdigest()
        preferences = current_preferences()
        prepared = []
        for video_id, operation, request_payload in children:
            payload = {key: value for key, value in request_payload.items()
                       if key not in {"_quota_reservation", "_execution_context", "_user_preferences", "_usage_estimate"}}
            payload["_execution_context"] = {"actor_id": context.actor_id, "request_id": context.request_id}
            if preferences is not None:
                payload["_user_preferences"] = preferences
            prepared.append({
                "video_id": video_id,
                "operation": operation,
                "payload": payload,
                "active_key": f"video:{video_id}:{operation}",
                "idempotency_key": f"{video_id}:{operation}",
                "job_id": new_ulid(),
            })
        keys = [item["idempotency_key"] for item in prepared]
        video_ids = sorted({item["video_id"] for item in prepared})
        operations = tuple(sorted({item["operation"] for item in prepared}))
        try:
            with self._session_factory.begin() as session:
                require_execution_lease(session, workspace_id)
                idempotent: dict[str, IdempotencyKey] = {}
                expired_keys: list[str] = []
                for record, now in session.execute(
                    select(IdempotencyKey, func.now())
                    .where(IdempotencyKey.scope_id == scope_id, IdempotencyKey.key.in_(keys))
                    .with_for_update()
                ).all():
                    if record.expires_at <= now:
                        expired_keys.append(record.key)
                    else:
                        idempotent[record.key] = record
                existing_status = dict(session.execute(
                    select(Job.id, Job.status)
                    .where(Job.id.in_([record.job_id for record in idempotent.values()]))
                ).all()) if idempotent else {}
                active: dict[tuple[str, str], tuple[str, str]] = {}
                for job_id, resource_id, operation, status in session.execute(
                    select(Job.id, Job.resource_id, Job.operation, Job.status)
                    .where(
                        Job.workspace_id == workspace_id,
                        Job.resource_id.in_(video_ids),
                        Job.operation.in_(operations),
                        Job.status.in_(_ACTIVE_JOB_STATUSES),
                    )
                    .order_by(Job.created_at.desc(), Job.id.desc())
                ).all():
                    active.setdefault((resource_id, operation), (job_id, status))
                parent = session.scalar(select(Job).where(Job.id == parent_id).with_for_update())
                if parent is None or parent.workspace_id != workspace_id:
                    raise ValueError("parent_job_id must reference a Job in the same Workspace.")
                if parent.cancel_requested_at is not None:
                    raise ControlPlaneConflictError("Parent batch has been cancelled.")
                if expired_keys:
                    session.execute(delete(IdempotencyKey).where(
                        IdempotencyKey.scope_id == scope_id, IdempotencyKey.key.in_(expired_keys)))
                results: list[SubmittedJob | None] = []
                to_create = []
                for item in prepared:
                    record = idempotent.get(item["idempotency_key"])
                    if record is not None:
                        if record.request_hash != _request_hash(item["payload"]):
                            # 幂等键复用冲突在逐任务路径中会被调度循环当作“已有任务”跳过。
                            results.append(SubmittedJob(id=record.job_id, created=False,
                                                        status=existing_status.get(record.job_id, "queued")))
                        else:
                            if record.job_id not in existing_status:
                                raise RuntimeError("Idempotency record references a missing job.")
                            results.append(SubmittedJob(id=record.job_id, created=False,
                                                        status=existing_status[record.job_id]))
                        continue
                    active_hit = active.get((item["video_id"], item["operation"]))
                    if active_hit is not None:
                        results.append(SubmittedJob(id=active_hit[0], created=False, status=active_hit[1]))
                        continue
                    to_create.append(item)
                    results.append(None)
                if to_create:
                    to_create_ids = sorted({item["video_id"] for item in to_create})
                    videos = {row.id: row for row in session.execute(
                        select(Video.id, Video.series_id, Video.deleted_at)
                        .where(Video.id.in_(to_create_ids)).with_for_update()
                    ).all()}
                    series_by_id = {row.id: row for row in session.execute(
                        select(Series.id, Series.workspace_id, Series.deleted_at)
                        .where(Series.id.in_(sorted({row.series_id for row in videos.values() if row.series_id})))
                        .with_for_update()
                    ).all()}
                    for item in to_create:
                        video = videos.get(item["video_id"])
                        series = series_by_id.get(video.series_id) if video is not None else None
                        if (video is None or video.deleted_at is not None or series is None
                                or series.workspace_id != workspace_id or series.deleted_at is not None):
                            raise LookupError("video not found in workspace")
                    durations = {row.id: (row.duration_ms, row.transcript_version) for row in session.execute(
                        select(Video.id, Video.duration_ms, VideoContentState.transcript_version)
                        .join(Series, Video.series_id == Series.id)
                        .outerjoin(VideoContentState, VideoContentState.video_id == Video.id)
                        .where(Series.workspace_id == context.workspace_id,
                               Video.deleted_at.is_(None), Video.id.in_(to_create_ids))
                    ).all()}
                    incoming, outgoing = self._token_estimate() if self._token_estimate is not None else (None, None)
                    profile = (current_preferences() or {}).get("model_profile")
                    prefers_multimodal = bool((current_preferences() or {}).get("ai_summary_multimodal_enabled"))
                    expires_at = datetime.now(timezone.utc) + timedelta(days=1)
                    jobs: list[Job] = []
                    events: list[JobEvent] = []
                    idempotency_rows: list[IdempotencyKey] = []
                    for item in to_create:
                        payload = item["payload"]
                        operation = item["operation"]
                        processing_mode = payload.get("processing_mode")
                        multimodal = processing_mode != "transcript" and (
                            self._multimodal_estimate() if self._multimodal_estimate is not None else prefers_multimodal)
                        child_operation = operation if operation not in {None, "generate_series_batch", "process_agent_video"} else (
                            "generate_transcript" if processing_mode == "transcript" else "generate_summary")
                        include_artifacts = child_operation == "generate_summary" and processing_mode != "transcript"
                        duration_ms, transcript_version = durations.get(item["video_id"], (None, None))
                        duration_seconds = duration_ms / 1000 if duration_ms is not None else None
                        estimate = UsageEstimate(
                            units=1,
                            operation_id=f"{item['job_id']}:{item['video_id']}",
                            operation=child_operation,
                            model_profile=profile,
                            multimodal_enabled=multimodal,
                            duration_seconds=duration_seconds,
                            input_tokens=incoming,
                            output_tokens=outgoing,
                            transcript_available=transcript_version is not None and transcript_version > 0,
                            artifacts=self.estimate_auto_artifacts(
                                f"{item['job_id']}:{item['video_id']}", profile, duration_seconds,
                            ) if include_artifacts else (),
                        )
                        if payload.get("manual_transcript") is not None:
                            estimate = replace(estimate, transcript_available=True)
                        if self._usage_estimator is not None and estimate.units:
                            estimate = self._usage_estimator(context, "video", item["video_id"], operation, estimate)
                        payload["_usage_estimate"] = asdict(estimate)
                        jobs.append(Job(
                            id=item["job_id"],
                            workspace_id=workspace_id,
                            parent_job_id=parent_id,
                            resource_type="video",
                            resource_id=item["video_id"],
                            operation=operation,
                            status="queued",
                            request_payload=payload,
                            actor_id=payload.get("_execution_context", {}).get("actor_id"),
                            accounting_status="none",
                            active_key=item["active_key"],
                        ))
                        events.append(JobEvent(
                            id=new_ulid(),
                            job_id=item["job_id"],
                            sequence=1,
                            stage="queued",
                            progress=0.0,
                            detail="任务已进入队列",
                        ))
                        idempotency_rows.append(IdempotencyKey(
                            id=new_ulid(),
                            scope_id=scope_id,
                            key=item["idempotency_key"],
                            request_hash=_request_hash(payload),
                            job_id=item["job_id"],
                            expires_at=expires_at,
                        ))
                    session.add_all(jobs)
                    session.flush()
                    session.add_all(events)
                    session.add_all(idempotency_rows)
                created = iter(item["job_id"] for item in to_create)
                return [result if result is not None else
                        SubmittedJob(id=next(created), created=True, status="queued") for result in results]
        except ControlPlaneConflictError:
            # 父任务在派发期间被取消：逐任务路径同样为每个子任务返回“未创建”，由调度循环跳过。
            return [SubmittedJob(id=parent_id, created=False, status="cancelled") for _ in children]
        except IntegrityError:
            # 并发写入撞上唯一约束时回退逐任务提交，由它按既有规则区分复用与跳过。
            return [self._submit_series_child(parent_claim, child) for child in children]

    def _submit_series_child(
        self,
        parent_claim: ClaimedJob,
        child: tuple[str, str, dict[str, Any]],
    ) -> SubmittedJob:
        video_id, operation, request_payload = child
        try:
            return self.submit(
                workspace_id=parent_claim.workspace_id,
                resource_type="video",
                resource_id=video_id,
                operation=operation,
                request_payload=request_payload,
                active_key=f"video:{video_id}:{operation}",
                idempotency_scope_id=parent_claim.id,
                idempotency_key=f"{video_id}:{operation}",
                parent_job_id=parent_claim.id,
            )
        except ControlPlaneConflictError:
            return SubmittedJob(id=parent_claim.id, created=False, status="cancelled")

    def request_index_refresh(self, workspace_id: str, *, action: str = "refresh_all",
        series_id: str | None = None, video_id: str | None = None) -> None:
        if action not in {"refresh_all", "refresh_series", "upsert_video", "delete_video", "delete_series"}:
            raise ValueError("Unsupported index mutation.")
        with self._session_factory.begin() as session:
            workspace = session.scalar(select(Workspace).where(Workspace.id == workspace_id,
                Workspace.deleted_at.is_(None)).with_for_update())
            if workspace is None:
                raise LookupError("workspace not found")
            if action in {"upsert_video", "delete_video"}:
                owned_series = session.scalar(select(Video.series_id).join(Series, Series.id == Video.series_id)
                    .where(Video.id == video_id, Series.workspace_id == workspace_id))
                if owned_series is None:
                    # A committed deletion event proves ownership after hard deletion.
                    deletion = session.scalar(select(OutboxEvent).where(
                        OutboxEvent.workspace_id == workspace_id,
                        OutboxEvent.aggregate_id == video_id,
                        OutboxEvent.event_type == "video_deleted"))
                    if deletion is not None:
                        owned_series = deletion.payload["series_id"]
                        action = "delete_video"
                if owned_series is None or (series_id is not None and series_id != owned_series):
                    raise LookupError("video not found in workspace")
                series_id = owned_series
            elif action != "refresh_all":
                if session.scalar(select(Series.id).where(Series.id == series_id,
                    Series.workspace_id == workspace_id)) is None:
                    deletion = session.scalar(select(OutboxEvent.id).where(
                        OutboxEvent.workspace_id == workspace_id,
                        OutboxEvent.aggregate_id == series_id,
                        OutboxEvent.event_type == "series_deleted"))
                    if deletion is None:
                        raise LookupError("series not found in workspace")
                    action = "delete_series"
            workspace.index_revision_requested += 1
            changes = dict(workspace.index_pending_changes)
            change = {"action": action, "revision": workspace.index_revision_requested,
                "series_id": series_id, "video_id": video_id}
            if action == "refresh_all":
                changes = {"workspace": change}
            elif action in {"delete_series", "refresh_series"}:
                changes = {key: item for key, item in changes.items() if item.get("series_id") != series_id}
                changes[f"series:{series_id}"] = change
            elif f"series:{series_id}" in changes:
                key = f"series:{series_id}"
                changes[key] = {**changes[key], "revision": workspace.index_revision_requested}
            else:
                changes[f"video:{video_id}"] = change
            workspace.index_pending_changes = changes
            self._ensure_index_job(session, workspace_id)

    @staticmethod
    def _ensure_index_job(session, workspace_id: str) -> None:
        key = f"workspace:{workspace_id}:refresh_rag_index"
        active = session.scalar(select(Job.id).where(Job.active_key == key))
        if active is not None:
            return
        job_id = new_ulid()
        session.add(Job(id=job_id, workspace_id=workspace_id, resource_type="workspace",
            resource_id=workspace_id, operation="refresh_rag_index", status="queued",
            request_payload={"workspace_id": workspace_id}, active_key=key))
        session.flush()
        session.add(JobEvent(id=new_ulid(), job_id=job_id, sequence=1, stage="queued", progress=0.0))

    def index_generation(self, workspace_id: str) -> str | None:
        with self._session_factory() as session:
            return session.scalar(select(Workspace.index_generation).where(Workspace.id == workspace_id))

    def index_refresh_revision(self, workspace_id: str) -> int:
        with self._session_factory() as session:
            value = session.scalar(select(Workspace.index_revision_requested).where(Workspace.id == workspace_id))
            if value is None:
                raise LookupError("workspace not found")
            return value

    def index_refresh_plan(self, workspace_id: str) -> IndexRefreshPlan:
        with self._session_factory() as session:
            workspace = session.get(Workspace, workspace_id)
            if workspace is None:
                raise LookupError("workspace not found")
            return IndexRefreshPlan(workspace.index_revision_requested, workspace.index_generation,
                tuple(dict(change) for change in workspace.index_pending_changes.values()),
                workspace.index_revision_completed)

    def complete_index_refresh(self, claim: ClaimedJob, revision: int, generation: str) -> None:
        with self._session_factory.begin() as session:
            self._owned_job(session, claim)
            workspace = session.scalar(select(Workspace).where(Workspace.id == claim.workspace_id).with_for_update())
            workspace.index_generation = generation
            workspace.index_revision_completed = max(workspace.index_revision_completed, revision)
            workspace.index_pending_changes = {
                key: change for key, change in workspace.index_pending_changes.items()
                if change["revision"] > revision
            }

    def children(self, job_id: str, *, workspace_id: str) -> list[JobSnapshot]:
        with self._session_factory() as session:
            jobs = session.scalars(select(Job).where(Job.parent_job_id == job_id,
                Job.workspace_id == workspace_id).order_by(Job.created_at, Job.id)).all()
            return [_snapshot(job) for job in jobs]

    def get_with_children(self, job_id: str, *, workspace_id: str) -> tuple[JobSnapshot | None, list[JobSnapshot]]:
        """一次读取任务与其直接子任务，用于系列批量的进度轮询。"""
        with self._session_factory() as session:
            jobs = session.scalars(
                select(Job)
                .where(Job.workspace_id == workspace_id, or_(Job.id == job_id, Job.parent_job_id == job_id))
                .order_by(Job.created_at, Job.id)
            ).all()
        parent = next((job for job in jobs if job.id == job_id), None)
        if parent is None:
            return None, []
        return _snapshot(parent), [_snapshot(job) for job in jobs if job.parent_job_id == job_id]

    def get_with_children_and_events(
        self, job_id: str, *, workspace_id: str
    ) -> tuple[JobSnapshot | None, list[JobSnapshot], dict[str, list[JobEventSnapshot]]]:
        """一次读取父任务、子任务及各自的事件历史，用于系列批量进度轮询。"""

        with self._session_factory() as session:
            rows = session.execute(
                select(Job, JobEvent)
                .outerjoin(JobEvent, JobEvent.job_id == Job.id)
                .where(Job.workspace_id == workspace_id, or_(Job.id == job_id, Job.parent_job_id == job_id))
                .order_by(Job.created_at, Job.id, JobEvent.sequence)
            ).all()
        jobs: dict[str, Job] = {}
        histories: dict[str, list[JobEventSnapshot]] = {}
        for job, event in rows:
            jobs.setdefault(job.id, job)
            if event is not None:
                histories.setdefault(job.id, []).append(_event_snapshot(event, started_at=job.started_at))
        parent = jobs.get(job_id)
        if parent is None:
            return None, [], {}
        children = [_snapshot(job) for job in jobs.values() if job.parent_job_id == job_id]
        return _snapshot(parent), children, histories

    def claim(
        self,
        *,
        worker_id: str,
        lease_seconds: int,
        operations: frozenset[str] | None = None,
    ) -> ClaimedJob | None:
        if not worker_id.strip() or lease_seconds < 1:
            raise ValueError("worker_id and a positive lease_seconds are required.")
        if operations is not None and not operations:
            raise ValueError("operations must be non-empty when supplied.")
        with (self._queue_policy.lock() if self._queue_policy is not None else nullcontext()), self._session_factory.begin() as session:
            # 领取语句自带数据库时钟，空轮询不再单独执行一次 SELECT now()；
            # 过期租约改由维护循环调用 recover_expired_leases() 周期恢复。
            statement = select(Job, func.now()).where(
                Job.status.in_(("queued", "retrying")),
                Job.available_at <= func.now(),
                Job.cancel_requested_at.is_(None),
            )
            if operations is not None:
                statement = statement.where(Job.operation.in_(operations))
            row = session.execute(
                statement
                .order_by(*(self._queue_policy.scheduling_order() if self._queue_policy is not None else (Job.available_at, Job.created_at)))
                .with_for_update(skip_locked=True)
                .limit(1)
            ).first()
            if row is None:
                return None
            job, now = row[0], row[1]
            token = secrets.token_urlsafe(32)
            lease_expires_at = now + timedelta(seconds=lease_seconds)
            job.status = "running"
            job.attempt_count += 1
            job.claimed_by = worker_id
            job.lease_token = token
            job.lease_expires_at = lease_expires_at
            job.started_at = job.started_at or now
            session.add(
                JobAttempt(
                    id=new_ulid(),
                    job_id=job.id,
                    attempt_no=job.attempt_count,
                    worker_id=worker_id,
                    lease_token=token,
                    started_at=now,
                    heartbeat_at=now,
                )
            )
            self._append_event(session, job.id, "running", "claimed", 0.0, "正在准备任务")
            return ClaimedJob(
                id=job.id,
                workspace_id=job.workspace_id,
                resource_type=job.resource_type,
                resource_id=job.resource_id,
                operation=job.operation,
                request_payload=dict(job.request_payload),
                attempt_no=job.attempt_count,
                worker_id=worker_id,
                lease_token=token,
                lease_expires_at=lease_expires_at,
                parent_job_id=job.parent_job_id,
            )

    def renew_lease(self, claim: ClaimedJob, *, lease_seconds: int) -> datetime:
        with self._session_factory.begin() as session:
            job, now, _ = self._owned_job(session, claim)
            expires_at = now + timedelta(seconds=lease_seconds)
            job.lease_expires_at = expires_at
            attempt = session.scalar(
                select(JobAttempt).where(
                    JobAttempt.job_id == claim.id,
                    JobAttempt.attempt_no == claim.attempt_no,
                    JobAttempt.lease_token == claim.lease_token,
                )
            )
            if attempt is None:
                raise JobLeaseLostError("Job attempt is missing.")
            attempt.heartbeat_at = now
            return expires_at

    def append_progress(
        self,
        claim: ClaimedJob,
        *,
        stage: str,
        progress: float | None,
        detail: str | None,
        allow_cancelling: bool = False,
    ) -> None:
        with self._session_factory.begin() as session:
            job, _, sequence = self._owned_job(session, claim, allow_cancelling=allow_cancelling)
            self._append_event(session, job.id, job.status, stage, progress, detail, sequence=sequence)

    def cancel_requested(self, claim: ClaimedJob) -> bool:
        with self._session_factory() as session:
            job = session.get(Job, claim.id)
            if job is None:
                raise JobLeaseLostError("Job no longer exists.")
            if job.claimed_by != claim.worker_id or job.lease_token != claim.lease_token:
                raise JobLeaseLostError("Job lease was replaced.")
            return job.cancel_requested_at is not None or job.status in {"cancelling", "cancelled"}

    def request_cancel(self, job_id: str, *, workspace_id: str | None = None) -> JobSnapshot | None:
        with self._session_factory.begin() as session:
            # 加锁读取任务行时一并取回数据库时钟，取消时间戳不再单独查询。
            statement = select(Job, func.now()).where(Job.id == job_id)
            if workspace_id is not None:
                statement = statement.where(Job.workspace_id == workspace_id)
            row = session.execute(statement.with_for_update()).first()
            if row is None:
                return None
            job, now = row[0], row[1]
            if job.operation == "generate_series_batch":
                children = session.scalars(select(Job).where(Job.parent_job_id == job.id,
                    Job.workspace_id == job.workspace_id).with_for_update()).all()
                for child in children:
                    self._request_cancel_locked(session, child, now)
            snapshot = self._request_cancel_locked(session, job, now)
        self.finalize_accounting(job_id, workspace_id=workspace_id)
        return snapshot

    def estimate_usage(self, context, resource_type, resource_id, operation_id, *, processing_mode=None, video_ids=None, operation=None):
        if processing_mode not in {None, "summary", "transcript"}:
            raise ValueError("Unsupported processing mode.")
        with self._session_factory() as session:
            query = select(
                Video.id,
                Video.duration_ms,
                Video.content_version,
                VideoContentState.transcript_version,
            ).join(Series, Video.series_id == Series.id).outerjoin(
                VideoContentState, VideoContentState.video_id == Video.id,
            ).where(Series.workspace_id == context.workspace_id, Video.deleted_at.is_(None))
            if resource_type == "video":
                rows = session.execute(query.where(Video.id == resource_id)).all()
            elif resource_type == "series":
                if video_ids is not None:
                    if not video_ids:raise ValueError('At least one video must be selected.')
                    query=query.where(Video.id.in_(video_ids))
                pending = (
                    (VideoContentState.transcript_version.is_(None))
                    | (VideoContentState.transcript_version < Video.content_version)
                    if processing_mode == "transcript"
                    else Video.content_version == 0
                )
                rows = session.execute(query.where(Series.id == resource_id,
                    True if operation in SERIES_WIDE_OPERATIONS else pending)).all()
            else:
                rows = []
        incoming, outgoing = self._token_estimate() if self._token_estimate is not None else (None, None)
        profile = (current_preferences() or {}).get("model_profile")
        multimodal = processing_mode != 'transcript' and (
            self._multimodal_estimate() if self._multimodal_estimate is not None else
            bool((current_preferences() or {}).get('ai_summary_multimodal_enabled')))
        if operation in SERIES_WIDE_OPERATIONS:
            estimate = UsageEstimate(units=1 if rows else 0, operation_id=operation_id, operation=operation,
                model_profile=profile, input_tokens=incoming, output_tokens=outgoing, transcript_available=True)
            return self._usage_estimator(context,resource_type,resource_id,operation,estimate) if self._usage_estimator is not None else estimate
        child_operation = operation if operation not in {None, "generate_series_batch", "process_agent_video"} else (
            "generate_transcript" if processing_mode == "transcript" else "generate_summary")
        include_artifacts = child_operation == "generate_summary" and processing_mode != "transcript"
        estimates = tuple(
            UsageEstimate(
                units=1,
                operation_id=f"{operation_id}:{row.id}",
                operation=child_operation,
                model_profile=profile,
                multimodal_enabled=multimodal,
                duration_seconds=(row.duration_ms / 1000 if row.duration_ms is not None else None),
                input_tokens=incoming,
                output_tokens=outgoing,
                transcript_available=row.transcript_version is not None and row.transcript_version > 0,
                artifacts=self.estimate_auto_artifacts(f"{operation_id}:{row.id}", profile,
                    row.duration_ms / 1000 if row.duration_ms is not None else None) if include_artifacts else (),
            )
            for row in rows
        )
        if resource_type == "series":
            estimate = UsageEstimate(
                units=len(estimates), operation_id=operation_id, operation="generate_series_batch",
                model_profile=profile, children=estimates,
            )
        else:
            estimate = estimates[0] if estimates else UsageEstimate(units=0, operation_id=operation_id, model_profile=profile)
        return self._usage_estimator(context,resource_type,resource_id,operation,estimate) if self._usage_estimator is not None and estimate.units else estimate

    def estimate_auto_artifacts(self, operation_id, profile, duration_seconds=None):
        from backend.core.preferences import AUTO_ARTIFACT_OPERATIONS
        enabled = (current_preferences() or {}).get("auto_generate_artifacts", [])
        if not enabled:
            return ()
        incoming, outgoing = self._token_estimate() if self._token_estimate is not None else (None, None)
        return tuple(UsageEstimate(units=1, operation_id=f"{operation_id}:{artifact}",
            operation=AUTO_ARTIFACT_OPERATIONS[artifact], model_profile=profile,
            input_tokens=counts[0], output_tokens=counts[1], transcript_available=True)
            for artifact in enabled
            for counts in [(0, 0) if artifact == "courseware" else (self._artifact_token_estimate(duration_seconds, artifact, profile)
                if self._artifact_token_estimate is not None else (incoming,outgoing))])

    def admission(self, context, units, duration_seconds=0.0):
        return (self._queue_policy.admit(actor_id=context.actor_id, units=units, duration_seconds=duration_seconds)
            if self._queue_policy is not None else nullcontext())

    def in_transaction(self, sessions):
        """Reuse metering dependencies while the caller owns queue admission and SQL commit."""
        return SqlJobRepository(sessions,quota_guard=self._quota_guard,usage_meter=self._usage_meter,
            token_estimate=self._token_estimate,multimodal_estimate=self._multimodal_estimate,
            # Imported rows are uncommitted; host content readers cannot see them yet.
            artifact_token_estimate=self._artifact_token_estimate)

    def submission_for_key(self, context, key):
        scope=hashlib.sha256((context.workspace_id+':'+context.actor_id).encode()).hexdigest()
        with self._session_factory() as session:
            job=session.scalar(select(Job).join(IdempotencyKey,IdempotencyKey.job_id==Job.id).where(
                IdempotencyKey.scope_id==scope,IdempotencyKey.key==key,
                Job.workspace_id==context.workspace_id,Job.actor_id==context.actor_id))
            if job is None:return None
            from backend.core.jobs import job_snapshot_payload
            return {**job_snapshot_payload(_snapshot(job)), 'video_ids':job.request_payload.get('video_ids',[])}

    def measured_usage(self, session, job, *, totals_by_operation=None, durations_by_video=None):
        """汇总本任务的计费用量；整批只按 (workspace,actor) 分组读取一次账本与时长。"""
        children = session.scalars(select(Job).where(Job.parent_job_id == job.id)).all() if job.operation == "generate_series_batch" else []
        completed = [item for item in children if item.status == "succeeded" or item.result_content_version is not None] if job.operation == "generate_series_batch" else ([job] if job.status == "succeeded" or job.result_content_version is not None else [])
        video_ids = [item.resource_id for item in completed if item.resource_type == "video"]
        if durations_by_video is None:
            rows = session.execute(select(Video.id, Video.duration_ms).where(Video.id.in_(video_ids))).all() if video_ids else []
            durations_by_video = {row[0]: row[1] for row in rows}
        if totals_by_operation is None:
            # 父任务与全部子任务（含自动产物记录）的合计一次取回；按各自 workspace/actor 分组保持过滤口径。
            grouped_ids: dict[tuple[str, str | None], list[str]] = {}
            for item in [job, *children]:
                ids = grouped_ids.setdefault((item.workspace_id, item.actor_id), [])
                ids.append(item.id)
                ids.extend(artifact_id for artifact_id, _ in _auto_artifact_operation_ids(item))
            store = MySqlLlmUsageStore(self._session_factory)
            totals_by_operation = {}
            for (workspace_id, actor_id), operation_ids in grouped_ids.items():
                totals_by_operation.update(store.totals_by_operation(
                    range_key="all", workspace_id=workspace_id, actor_id=actor_id, operation_ids=operation_ids))
            operation_ids = [job.id, *(item.id for item in children)]
            if len(grouped_ids) == 1:
                # 同一过滤口径：父记录的合计即这批 id 的和，无需再查。
                cached = [totals_by_operation.get(operation_id, LlmUsageTotals(0, 0, 0))
                          for operation_id in operation_ids]
                totals = LlmUsageTotals(*(sum(getattr(item, name) for item in cached)
                    for name in ("prompt_tokens", "completion_tokens", "total_tokens")))
            else:
                # 子任务由同一请求上下文创建，workspace/actor 与父一致，常规路径不可达；
                # 保留回退以兼容历史数据，按父任务口径单独聚合，保持原语义。
                totals = store.total(range_key="all", workspace_id=job.workspace_id,
                    actor_id=job.actor_id, operation_ids=operation_ids)
        else:
            totals = totals_by_operation.get(job.id, LlmUsageTotals(0, 0, 0))
        durations = [durations_by_video[resource_id] for resource_id in video_ids if resource_id in durations_by_video]
        seconds = sum(durations) / 1000 if durations and all(value is not None for value in durations) else None
        preferences = job.request_payload.get("_user_preferences", {})
        artifacts = []
        for artifact_id, operation in _auto_artifact_operation_ids(job):
            artifact_totals = totals_by_operation.get(artifact_id, LlmUsageTotals(0, 0, 0))
            artifacts.append(UsageRecord(units=1 if artifact_totals.total_tokens else 0,
                operation_id=artifact_id, operation=operation,
                model_profile=preferences.get("model_profile"), input_tokens=artifact_totals.prompt_tokens,
                output_tokens=artifact_totals.completion_tokens, transcript_available=True))
        return UsageRecord(units=len(completed), operation_id=job.id, operation=job.operation,
                           model_profile=preferences.get("model_profile"), duration_seconds=seconds,
                           input_tokens=totals.prompt_tokens, output_tokens=totals.completion_tokens,
                           transcript_available=job.request_payload.get("_usage_estimate", {}).get("transcript_available"),
                           multimodal_enabled=job.request_payload.get("_usage_estimate", {}).get("multimodal_enabled", False),
                           children=tuple(self.measured_usage(session, child, totals_by_operation=totals_by_operation,
                               durations_by_video=durations_by_video) for child in completed) if children else (),
                           artifacts=tuple(artifacts))

    def mark_series_batch_waiting(self, claim, *, child_count: int) -> None:
        if child_count < 1:
            raise ValueError("A waiting series batch requires at least one child.")
        with self._session_factory.begin() as session:
            job, now, sequence = self._owned_job(session, claim)
            job.status = "waiting_children"
            job.claimed_by = None
            job.lease_token = None
            job.lease_expires_at = None
            self._finish_attempt(session, claim, now, outcome="dispatched")
            self._append_event(
                session, job.id, "waiting_children", "waiting_children", 0.0,
                f"已创建 {child_count} 个视频子任务，等待全部结束", sequence=sequence,
            )

    def reconcile_series_batches(self, limit=20) -> list[tuple[str, str]]:
        terminal = {"succeeded", "failed", "cancelled"}
        child = Job.__table__.alias("batch_child")
        finalized: list[tuple[str, str]] = []
        with self._session_factory.begin() as session:
            # 父任务扫描语句内嵌数据库时钟：没有待收尾批次时不再单独读一次 now()，
            # 有批次时收尾时间戳与扫描共用同一语句时钟。
            rows = session.execute(
                select(Job, func.now()).where(
                    Job.operation == "generate_series_batch",
                    Job.status.in_(("waiting_children", "cancelling")),
                    Job.lease_token.is_(None),
                    select(child.c.id).where(child.c.parent_job_id == Job.id).exists(),
                    ~select(child.c.id).where(child.c.parent_job_id == Job.id,
                        child.c.status.not_in(terminal)).exists(),
                ).order_by(Job.created_at).limit(limit).with_for_update(skip_locked=True)
            ).all()
            # 一次 IN 加锁取回全部待收尾父任务的子任务，替代逐父一次 SELECT。
            # 父扫描用 skip_locked 保证各 worker 拿到的父集合互斥，子任务因此
            # 互不重叠；子任务的加锁范围与逐父查询一致。
            children_by_parent: dict[str, list[Job]] = {}
            if rows:
                for child_job in session.scalars(
                    select(Job)
                    .where(Job.parent_job_id.in_([parent.id for parent, _ in rows]))
                    .with_for_update()
                ).all():
                    children_by_parent.setdefault(child_job.parent_job_id, []).append(child_job)
            for parent, now in rows:
                children = children_by_parent.get(parent.id, [])
                if not children:
                    continue
                if any(child.status not in terminal for child in children):
                    continue
                if parent.cancel_requested_at is not None or any(child.status == "cancelled" for child in children):
                    status, detail = "cancelled", "系列任务已取消"
                elif any(child.status == "failed" for child in children):
                    status, detail = "failed", "系列任务中存在失败的视频"
                    parent.failure_code = "child_generation_failed"
                    parent.failure_detail = detail
                else:
                    status, detail = "succeeded", "系列全部视频处理完成"
                parent.status = status
                parent.active_key = None
                parent.claimed_by = None
                parent.lease_token = None
                parent.lease_expires_at = None
                parent.finished_at = now
                self._append_event(session, parent.id, status, status, 100.0, detail)
                finalized.append((parent.id, parent.workspace_id))
        return finalized

    def finalize_accounting(self, job_id: str, *, workspace_id: str) -> None:
        """Finalize after host success. Host settlement and metering must be idempotent."""
        if self._quota_guard is None:
            return
        with self._session_factory.begin() as session:
            job = session.scalar(select(Job).where(Job.id == job_id, Job.workspace_id == workspace_id).with_for_update())
            if job is None or job.status not in {"succeeded", "failed", "cancelled"}:
                return
            payload = dict(job.request_payload)
            reservation = dict(payload.get("_quota_reservation", {}))
            if not reservation or reservation.get("finalized") is True:
                return
            context = _context_from_reservation(reservation)
            if not reservation.get("id") or context is None:
                raise ValueError("Invalid accounting ownership metadata.")
            if job.operation == "generate_series_batch":
                children = session.scalars(select(Job).where(Job.parent_job_id == job.id)).all()
                if any(child.status not in {"succeeded", "failed", "cancelled"} for child in children):
                    return
            actual = self.measured_usage(session, job)
            if actual.units:
                self._quota_guard.settle(reservation["id"], actual)
                if self._usage_meter is not None:
                    self._usage_meter.record(context, actual)
            else:
                self._quota_guard.release(reservation["id"], f"job {job.status}")
            reservation["finalized"] = True
            payload["_quota_reservation"] = reservation
            job.request_payload = payload
            job.accounting_status = "settled"

    def retry_accounting(self, limit=20):
        with self._session_factory() as session:
            rows = session.execute(select(Job.id, Job.workspace_id).where(Job.accounting_status == "pending", Job.status.in_(("succeeded", "failed", "cancelled"))).order_by(Job.finished_at).limit(limit)).all()
        for job_id, workspace_id in rows:
            try:
                self.finalize_accounting(job_id, workspace_id=workspace_id)
            except Exception:
                logging.getLogger(__name__).exception("Job accounting remains pending", extra={"job_id": job_id})

    def list_jobs(self, *, workspace_id=None, actor_id=None, status=None, operation=None, offset=0, limit=50, user_tasks=True):
        if offset < 0 or not 1 <= limit <= 100:
            raise ValueError("Invalid task pagination.")
        query = self._jobs_query(workspace_id, actor_id, status, operation, user_tasks)
        with self._session_factory() as session:
            rows = session.execute(
                query.add_columns(func.count().over().label("total_count"))
                .order_by(Job.created_at.desc(), Job.id.desc()).offset(offset).limit(limit)
            ).all()
            if not rows:
                # 空页（例如 offset 越界）时窗口计数没有行可依附，回退为单独计数。
                total = session.scalar(select(func.count()).select_from(query.subquery()))
                return {"total": total, "items": []}
            return {"total": rows[0][1], "items": [_snapshot(row[0]) for row in rows]}

    def job_statistics(self, *, workspace_id=None, actor_id=None, user_tasks=True):
        query = self._jobs_query(workspace_id, actor_id, None, None, user_tasks).subquery()
        with self._session_factory() as session:
            return dict(session.execute(select(query.c.status, func.count()).group_by(query.c.status)).all())

    @staticmethod
    def _jobs_query(workspace_id, actor_id, status, operation, user_tasks):
        query = select(Job)
        if workspace_id is not None:
            query = query.where(Job.workspace_id == workspace_id)
        if actor_id is not None:
            query = query.where(Job.actor_id == actor_id)
        if status is not None:
            if status not in {"queued", "running", "retrying", "cancelling", "succeeded", "failed", "cancelled"}:
                raise ValueError("Unsupported task status.")
            query = query.where(Job.status == status)
        if operation is not None:
            query = query.where(Job.operation == operation)
        if user_tasks:
            query = query.where(Job.actor_id.is_not(None), Job.resource_type.in_(("video", "series")), Job.operation != "generate_series_batch")
        return query

    def request_cancel_for_resource(self, *, workspace_id: str, resource_id: str, operation: str) -> JobSnapshot | None:
        with self._session_factory() as session:
            job_id = session.scalar(
                select(Job.id)
                .where(Job.workspace_id == workspace_id, Job.resource_id == resource_id, Job.operation == operation, Job.status.in_(("queued", "retrying", "running", "cancelling")))
                .order_by(Job.created_at.desc())
                .limit(1)
            )
        return self.request_cancel(job_id, workspace_id=workspace_id) if job_id is not None else None

    def request_cancel_series_generation(self, *, workspace_id: str, series_id: str, run_id: str | None = None) -> list[JobSnapshot]:
        """Cancel an active series batch and every generation child it owns."""

        active_statuses = _ACTIVE_JOB_STATUSES
        with self._session_factory.begin() as session:
            # 父任务加锁读取同时带回数据库时钟，取消时间戳不再单独查询。
            row = session.execute(
                select(Job, func.now())
                .where(
                    Job.workspace_id == workspace_id,
                    Job.resource_id == series_id,
                    Job.operation == "generate_series_batch",
                )
                .order_by(Job.created_at.desc())
                .with_for_update()
                .limit(1)
            ).first()
            if row is None:
                return []
            parent, now = row[0], row[1]
            parent_run_id = parent.request_payload.get("run_id")
            if run_id is not None and parent_run_id != run_id:
                return []
            jobs = list(
                session.scalars(
                    select(Job)
                    .where(
                        Job.workspace_id == workspace_id,
                        Job.status.in_(active_statuses),
                        (Job.id == parent.id) | (Job.parent_job_id == parent.id),
                    )
                    .with_for_update()
                )
            )
            terminal = {"succeeded", "failed", "cancelled"}
            if parent.status in terminal and any(job.id != parent.id for job in jobs):
                parent.active_key = f"series:{parent.resource_id}:generate_series_batch"
                parent.finished_at = None
                parent.failure_code = None
                parent.failure_detail = None
                parent.cancel_requested_at = now
                parent.status = "cancelling"
                self._append_event(session, parent.id, "cancelling", "cancelling", None, "已请求取消系列任务")
            elif parent.status == "waiting_children":
                parent.cancel_requested_at = now
                parent.status = "cancelling"
                self._append_event(session, parent.id, "cancelling", "cancelling", None, "已请求取消系列任务")
            elif parent.status in active_statuses:
                self._request_cancel_locked(session, parent, now)
            snapshots = [
                self._request_cancel_locked(session, job, now)
                for job in jobs
                if job.id != parent.id
            ]
            return [_snapshot(parent), *snapshots]

    def mark_cancelled(self, claim: ClaimedJob, *, detail: str) -> None:
        with self._session_factory.begin() as session:
            job, now, sequence = self._owned_job(session, claim, allow_cancelling=True)
            job.status = "cancelled"
            job.active_key = None
            job.finished_at = now
            job.lease_expires_at = None
            self._finish_attempt(session, claim, now, outcome="cancelled")
            self._append_event(session, job.id, "cancelled", "cancelled", None, detail, sequence=sequence)

    def succeed(self, claim: ClaimedJob, *, detail: str) -> bool:
        """Atomically finish a worker-owned Job, unless its handler already finished it."""

        with self._session_factory.begin() as session:
            row = session.execute(select(Job, func.now()).where(Job.id == claim.id).with_for_update()).first()
            if row is None:
                raise JobLeaseLostError("Job no longer exists.")
            current, now = row[0], row[1]
            if current.status in {"succeeded", "cancelled"}:
                return False
            # 同一行已加锁并带出时钟，直接校验所有权，不再重复读取任务行。
            self._require_owned(current, claim, now, allow_cancelling=True)
            job = current
            if job.cancel_requested_at is not None:
                job.status = "cancelled"
                job.active_key = None
                job.claimed_by = None
                job.lease_token = None
                job.lease_expires_at = None
                job.finished_at = now
                self._finish_attempt(session, claim, now, outcome="cancelled")
                self._append_event(session, job.id, "cancelled", "cancelled", None, "任务已取消")
                return True
            job.status = "succeeded"
            job.active_key = None
            job.claimed_by = None
            job.lease_token = None
            job.lease_expires_at = None
            job.finished_at = now
            self._finish_attempt(session, claim, now, outcome="succeeded")
            self._append_event(session, job.id, "succeeded", "succeeded", 100.0, detail)
            if claim.operation == "refresh_rag_index":
                workspace = session.scalar(select(Workspace).where(Workspace.id == claim.workspace_id).with_for_update())
                if workspace.index_revision_requested > workspace.index_revision_completed:
                    session.flush()
                    self._ensure_index_job(session, claim.workspace_id)
            return True

    def fail(self, claim: ClaimedJob, *, failure_code: str, failure_detail: str, retry_delay_seconds: int | None) -> None:
        """记录一次失败；还有重试次数时转为 retrying，否则终止为 failed。

        自动重试对用户静默：重试期间不在任务上留错误信息（本次尝试的错误仍记在
        attempt 记录里供排查），只有重试用尽才把错误展示给用户。
        """
        with self._session_factory.begin() as session:
            job, now, sequence = self._owned_job(session, claim, allow_cancelling=True)
            if job.cancel_requested_at is not None:
                job.status = "cancelled"
                job.active_key = None
                job.finished_at = now
                self._finish_attempt(session, claim, now, outcome="cancelled")
                self._append_event(session, job.id, "cancelled", "cancelled", None, "任务已取消", sequence=sequence)
                return
            job.failure_code = failure_code
            job.failure_detail = failure_detail
            job.lease_expires_at = None
            self._finish_attempt(session, claim, now, outcome="failed", failure_code=failure_code, failure_detail=failure_detail)
            if retry_delay_seconds is not None and job.attempt_count < job.max_attempts:
                job.failure_code = None
                job.failure_detail = None
                job.status = "retrying"
                job.claimed_by = None
                job.lease_token = None
                job.available_at = now + timedelta(seconds=retry_delay_seconds)
                self._append_event(session, job.id, "retrying", "retrying", None, "正在处理", sequence=sequence)
            else:
                job.status = "failed"
                job.active_key = None
                job.finished_at = now
                self._append_event(session, job.id, "failed", "failed", None, failure_detail, sequence=sequence)

    def get(self, job_id: str, *, workspace_id: str | None = None) -> JobSnapshot | None:
        with self._session_factory() as session:
            statement = select(Job).where(Job.id == job_id)
            if workspace_id is not None:
                statement = statement.where(Job.workspace_id == workspace_id)
            job = session.scalar(statement)
            return _snapshot(job) if job is not None else None

    def latest_for_resource(self, *, workspace_id: str, resource_id: str, operations: tuple[str, ...]) -> JobSnapshot | None:
        if not workspace_id or not resource_id or not operations:
            raise ValueError("workspace_id, resource_id and operations are required.")
        with self._session_factory() as session:
            job = session.scalar(
                select(Job)
                .where(Job.workspace_id == workspace_id, Job.resource_id == resource_id, Job.operation.in_(operations))
                .order_by(Job.created_at.desc())
                .limit(1)
            )
            return _snapshot(job) if job is not None else None

    def latest_for_resource_with_events(
        self, *, workspace_id: str, resource_id: str, operations: tuple[str, ...]
    ) -> tuple[JobSnapshot | None, dict[str, list[JobEventSnapshot]]]:
        """一次读取资源的最新任务及其事件历史，用于单视频状态快照轮询。"""
        if not workspace_id or not resource_id or not operations:
            raise ValueError("workspace_id, resource_id and operations are required.")
        latest_id = (
            select(Job.id)
            .where(Job.workspace_id == workspace_id, Job.resource_id == resource_id, Job.operation.in_(operations))
            .order_by(Job.created_at.desc())
            .limit(1)
            .scalar_subquery()
        )
        with self._session_factory() as session:
            rows = session.execute(
                select(Job, JobEvent)
                .outerjoin(JobEvent, JobEvent.job_id == Job.id)
                .where(Job.id == latest_id)
                .order_by(JobEvent.sequence)
            ).all()
        if not rows:
            return None, {}
        job = rows[0][0]
        history = [_event_snapshot(event, started_at=job.started_at) for _, event in rows if event is not None]
        return _snapshot(job), {job.id: history}

    def latest_for_resources_with_events(
        self, *, workspace_id: str, resource_ids: list[str], operations: tuple[str, ...]
    ) -> dict[str, tuple[JobSnapshot | None, dict[str, list[JobEventSnapshot]]]]:
        """一次读取多个资源各自的最新任务与事件历史，用于系列内逐视频状态快照轮询。"""
        if not workspace_id or not operations:
            raise ValueError("workspace_id and operations are required.")
        if not resource_ids:
            return {}
        ranked = (
            select(Job.id.label("job_id"), Job.resource_id.label("resource_id"),
                   func.row_number().over(partition_by=Job.resource_id, order_by=Job.created_at.desc()).label("rank"))
            .where(Job.workspace_id == workspace_id, Job.resource_id.in_(resource_ids), Job.operation.in_(operations))
            .subquery()
        )
        with self._session_factory() as session:
            rows = session.execute(
                select(Job, JobEvent)
                .join(ranked, ranked.c.job_id == Job.id)
                .outerjoin(JobEvent, JobEvent.job_id == Job.id)
                .where(ranked.c.rank == 1)
                .order_by(Job.resource_id, JobEvent.sequence)
            ).all()
        loaded: dict[str, tuple[JobSnapshot | None, dict[str, list[JobEventSnapshot]]]] = {
            resource_id: (None, {}) for resource_id in resource_ids}
        for job, event in rows:
            snapshot, histories = loaded[job.resource_id]
            if snapshot is None:
                snapshot = _snapshot(job)
                histories = {job.id: []}
                loaded[job.resource_id] = (snapshot, histories)
            if event is not None:
                histories[job.id].append(_event_snapshot(event, started_at=job.started_at))
        return loaded

    def latest_for_resource_batch_with_events(
        self, *, workspace_id: str, resource_id: str, operations: tuple[str, ...]
    ) -> tuple[JobSnapshot | None, list[JobSnapshot], dict[str, list[JobEventSnapshot]]]:
        """一次读取资源最新批量父任务、其子任务及各自事件历史，用于系列批量进度轮询。"""
        if not workspace_id or not resource_id or not operations:
            raise ValueError("workspace_id, resource_id and operations are required.")
        latest = (
            select(Job.id.label("latest_id"))
            .where(Job.workspace_id == workspace_id, Job.resource_id == resource_id, Job.operation.in_(operations))
            .order_by(Job.created_at.desc())
            .limit(1)
            .cte("latest_batch_job")
        )
        with self._session_factory() as session:
            rows = session.execute(
                select(Job, JobEvent, latest.c.latest_id)
                .join(latest, or_(Job.id == latest.c.latest_id, Job.parent_job_id == latest.c.latest_id))
                .outerjoin(JobEvent, JobEvent.job_id == Job.id)
                .where(Job.workspace_id == workspace_id)
                .order_by(Job.created_at, Job.id, JobEvent.sequence)
            ).all()
        if not rows:
            return None, [], {}
        parent_id = rows[0][2]
        jobs: dict[str, Job] = {}
        histories: dict[str, list[JobEventSnapshot]] = {}
        for job, event, _ in rows:
            jobs.setdefault(job.id, job)
            if event is not None:
                histories.setdefault(job.id, []).append(_event_snapshot(event, started_at=job.started_at))
        parent = jobs.get(parent_id)
        if parent is None:
            return None, [], {}
        return _snapshot(parent), [_snapshot(job) for job in jobs.values() if job.parent_job_id == parent_id], histories

    def active_for_resource(self, *, workspace_id: str, resource_id: str, operation: str) -> JobSnapshot | None:
        with self._session_factory() as session:
            job = session.scalar(
                select(Job)
                .where(
                    Job.workspace_id == workspace_id,
                    Job.resource_id == resource_id,
                    Job.operation == operation,
                    Job.status.in_(_ACTIVE_JOB_STATUSES),
                )
                .order_by(Job.created_at.desc())
                .limit(1)
            )
            return _snapshot(job) if job is not None else None

    def active_for_resources(
        self,
        *,
        workspace_id: str,
        resource_ids: list[str],
        operations: tuple[str, ...],
    ) -> set[tuple[str, str]]:
        """Return the (resource_id, operation) pairs that already have an active job."""
        if not resource_ids or not operations:
            return set()
        with self._session_factory() as session:
            rows = session.execute(
                select(Job.resource_id, Job.operation).where(
                    Job.workspace_id == workspace_id,
                    Job.resource_id.in_(resource_ids),
                    Job.operation.in_(operations),
                    Job.status.in_(_ACTIVE_JOB_STATUSES),
                )
            ).all()
            return {(row.resource_id, row.operation) for row in rows}

    def _request_cancel_locked(self, session: Session, job: Job, now: datetime) -> JobSnapshot:
        if job.status in {"succeeded", "failed", "cancelled"}:
            return _snapshot(job)
        job.cancel_requested_at = now
        if job.status in {"queued", "retrying"}:
            job.status = "cancelled"
            job.active_key = None
            job.finished_at = now
            self._append_event(session, job.id, "cancelled", "cancelled", None, "任务在执行前被取消")
        else:
            job.status = "cancelling"
            self._append_event(session, job.id, "cancelling", "cancelling", None, "已请求取消任务")
        return _snapshot(job)

    def _release_reservation(self, reservation: QuotaReservation | None, reason: str) -> None:
        if reservation is not None and self._quota_guard is not None:
            self._quota_guard.release(reservation.id, reason)

    def latest_event(self, job_id: str, *, workspace_id: str) -> JobEventSnapshot | None:
        with self._session_factory() as session:
            job = session.scalar(select(Job).where(Job.id == job_id, Job.workspace_id == workspace_id))
            event = session.scalar(
                select(JobEvent)
                .where(JobEvent.job_id == job_id)
                .order_by(JobEvent.sequence.desc())
                .limit(1)
            )
        if job is None or event is None:
            return None
        return JobEventSnapshot(
            sequence=event.sequence,
            status=job.status,
            stage=event.stage,
            progress=event.progress,
            detail=event.detail,
            occurred_at=event.created_at,
            started_at=job.started_at,
        )

    def events(self, job_id: str, *, after_sequence: int, workspace_id: str | None = None) -> list[JobEventSnapshot]:
        # 事件与任务开始时间一次连接取回，避免先为同一个 job 单独读一次任务行。
        statement = (
            select(JobEvent, Job.started_at)
            .join(Job, Job.id == JobEvent.job_id)
            .where(JobEvent.job_id == job_id, JobEvent.sequence > after_sequence)
        )
        if workspace_id is not None:
            statement = statement.where(Job.workspace_id == workspace_id)
        with self._session_factory() as session:
            rows = session.execute(statement.order_by(JobEvent.sequence)).all()
        return [_event_snapshot(event, started_at=started_at) for event, started_at in rows]

    def events_for_jobs(self, job_ids: list[str], *, after_sequence: int = 0, workspace_id: str | None = None) -> dict[str, list[JobEventSnapshot]]:
        """一次查询取回多个任务的事件，用于系列批量的进度轮询。"""
        if not job_ids:
            return {}
        statement = (
            select(JobEvent, Job.started_at)
            .join(Job, Job.id == JobEvent.job_id)
            .where(JobEvent.job_id.in_(job_ids), JobEvent.sequence > after_sequence)
        )
        if workspace_id is not None:
            statement = statement.where(Job.workspace_id == workspace_id)
        with self._session_factory() as session:
            rows = session.execute(statement.order_by(JobEvent.job_id, JobEvent.sequence)).all()
        grouped: dict[str, list[JobEventSnapshot]] = {}
        for event, started_at in rows:
            grouped.setdefault(event.job_id, []).append(_event_snapshot(event, started_at=started_at))
        return grouped

    def events_with_status(self, job_id: str, *, after_sequence: int, workspace_id: str | None = None) -> tuple[str, list[JobEventSnapshot]] | None:
        """一次读取任务状态与增量事件，保证终态与完成事件来自同一快照。"""
        statement = (
            select(Job.status, Job.started_at, JobEvent)
            .outerjoin(JobEvent, and_(JobEvent.job_id == Job.id, JobEvent.sequence > after_sequence))
            .where(Job.id == job_id)
        )
        if workspace_id is not None:
            statement = statement.where(Job.workspace_id == workspace_id)
        with self._session_factory() as session:
            rows = session.execute(statement.order_by(JobEvent.sequence)).all()
        if not rows:
            return None
        status, started_at = rows[0][0], rows[0][1]
        events = [_event_snapshot(event, started_at=started_at) for _, _, event in rows if event is not None]
        return status, events

    def recover_expired_leases(self) -> None:
        """恢复租约已过期的任务，由 worker 维护循环周期调用。"""
        with self._session_factory.begin() as session:
            self._recover_expired_leases(session)

    def _recover_expired_leases(self, session: Session) -> None:
        # 过期任务与数据库时钟一次取回；没有过期租约时整段提前返回，不读时钟。
        rows = session.execute(
            select(Job, func.now())
            .where(Job.status.in_(("running", "cancelling")), Job.lease_expires_at.is_not(None), Job.lease_expires_at < func.now())
            .with_for_update(skip_locked=True)
        ).all()
        if not rows:
            return
        now = rows[0][1]
        # 尝试记录与各任务下一条事件序号各用一条查询取回，替代逐任务两条查询。
        # 任务行已在扫描语句里加锁，同事务内按 max(sequence)+1 编号不会与他人竞争。
        job_ids = [job.id for job, _ in rows]
        attempts = {
            (attempt.job_id, attempt.attempt_no): attempt
            for attempt in session.scalars(
                select(JobAttempt).where(JobAttempt.job_id.in_(job_ids))
            ).all()
        }
        next_sequences = {
            event_job_id: (max_sequence or 0) + 1
            for event_job_id, max_sequence in session.execute(
                select(JobEvent.job_id, func.max(JobEvent.sequence))
                .where(JobEvent.job_id.in_(job_ids))
                .group_by(JobEvent.job_id)
            ).all()
        }
        for job, _ in rows:
            attempt = attempts.get((job.id, job.attempt_count))
            if attempt is not None and attempt.finished_at is None:
                attempt.finished_at = now
                attempt.outcome = "lost_lease"
                attempt.failure_code = "lease_lost"
                attempt.failure_detail = "Worker lease expired."
            sequence = next_sequences.get(job.id, 1)
            job.claimed_by = None
            job.lease_token = None
            job.lease_expires_at = None
            if job.cancel_requested_at is not None:
                job.status = "cancelled"
                job.active_key = None
                job.finished_at = now
                self._append_event(session, job.id, "cancelled", "cancelled", None, "Worker lease 过期后确认取消", sequence=sequence)
            elif job.attempt_count < job.max_attempts:
                job.status = "retrying"
                job.available_at = now
                self._append_event(session, job.id, "retrying", "lease_recovered", None, "Worker lease 已过期，任务将重试", sequence=sequence)
            else:
                job.status = "failed"
                job.active_key = None
                job.finished_at = now
                job.failure_code = "lease_lost"
                job.failure_detail = "Worker lease expired and retry budget is exhausted."
                self._append_event(session, job.id, "failed", "lease_lost", None, job.failure_detail, sequence=sequence)

    @staticmethod
    def _append_event(
        session: Session,
        job_id: str,
        status: str,
        stage: str,
        progress: float | None,
        detail: str | None,
        *,
        sequence: int | None = None,
    ) -> None:
        del status
        if sequence is None:
            sequence = (session.scalar(select(func.max(JobEvent.sequence)).where(JobEvent.job_id == job_id)) or 0) + 1
        session.add(JobEvent(id=new_ulid(), job_id=job_id, sequence=sequence, stage=stage, progress=progress, detail=detail))

    @staticmethod
    def _owned_job(
        session: Session, claim: ClaimedJob, *, allow_cancelling: bool = False
    ) -> tuple[Job, datetime, int]:
        # 所有权校验、数据库时钟与下一条事件序号一次取回；任务行锁保证同一任务的
        # 事件写入串行，序号在锁内读取不会重复，追加事件不再单独查询 MAX(sequence)。
        next_sequence = (
            select(func.coalesce(func.max(JobEvent.sequence), 0) + 1)
            .where(JobEvent.job_id == Job.id)
            .scalar_subquery()
        )
        row = session.execute(
            select(Job, func.now(), next_sequence).where(Job.id == claim.id).with_for_update()
        ).first()
        if row is None:
            raise JobLeaseLostError("Job lease is no longer valid.")
        job, now, sequence = row[0], row[1], row[2]
        SqlJobRepository._require_owned(job, claim, now, allow_cancelling=allow_cancelling)
        return job, now, sequence

    @staticmethod
    def _require_owned(job: Job, claim: ClaimedJob, now: datetime, *, allow_cancelling: bool = False) -> None:
        statuses = ("running", "cancelling") if allow_cancelling else ("running",)
        if (
            job.status not in statuses
            or job.claimed_by != claim.worker_id
            or job.lease_token != claim.lease_token
            or job.lease_expires_at is None
            or job.lease_expires_at <= now
        ):
            raise JobLeaseLostError("Job lease is no longer valid.")

    @staticmethod
    def _finish_attempt(
        session: Session,
        claim: ClaimedJob,
        now: datetime,
        *,
        outcome: str,
        failure_code: str | None = None,
        failure_detail: str | None = None,
    ) -> None:
        attempt = session.scalar(
            select(JobAttempt).where(
                JobAttempt.job_id == claim.id,
                JobAttempt.attempt_no == claim.attempt_no,
                JobAttempt.lease_token == claim.lease_token,
            )
        )
        if attempt is None:
            raise JobLeaseLostError("Job attempt is missing.")
        attempt.finished_at = now
        attempt.outcome = outcome
        attempt.failure_code = failure_code
        attempt.failure_detail = failure_detail


def _event_snapshot(row: JobEvent, *, started_at: datetime | None) -> JobEventSnapshot:
    return JobEventSnapshot(
        sequence=row.sequence,
        # 重放历史步骤时不能把它们都标成当前终态，否则客户端会在
        # 第一条旧事件处关闭连接，丢失后面的真实步骤和完成事件。
        status=(row.stage if row.stage in {"queued", "retrying", "cancelling", "succeeded", "failed", "cancelled"} else "running"),
        stage=row.stage,
        progress=row.progress,
        detail=row.detail,
        occurred_at=row.created_at,
        started_at=started_at,
    )


def _snapshot(job: Job) -> JobSnapshot:
    return JobSnapshot(
        id=job.id,
        workspace_id=job.workspace_id,
        parent_job_id=job.parent_job_id,
        resource_type=job.resource_type,
        resource_id=job.resource_id,
        operation=job.operation,
        status=job.status,
        attempt_count=job.attempt_count,
        max_attempts=job.max_attempts,
        cancel_requested=job.cancel_requested_at is not None,
        failure_code=job.failure_code,
        failure_detail=job.failure_detail,
        result_content_version=job.result_content_version,
        started_at=job.started_at,
        finished_at=job.finished_at,
        actor_id=job.actor_id, created_at=job.created_at, accounting_status=job.accounting_status,
    )


def _context_from_reservation(payload: dict[str, object]) -> WorkspaceContext | None:
    workspace_id, actor_id, request_id = payload.get("workspace_id"), payload.get("actor_id"), payload.get("request_id")
    if not all(isinstance(value, str) and value.strip() for value in (workspace_id, actor_id, request_id)):
        return None
    return WorkspaceContext(workspace_id=workspace_id, actor_id=actor_id, request_id=request_id)


def _auto_artifact_operation_ids(job: Job) -> list[tuple[str, str]]:
    """该任务记账引用的自动产物 `(用量记录 id, 操作名)` 列表；不适用的任务为空。"""
    if job.operation not in {"generate_summary", "process_agent_video"}:
        return []
    if job.request_payload.get("processing_mode", "summary") == "transcript":
        return []
    from backend.core.preferences import AUTO_ARTIFACT_OPERATIONS
    preferences = job.request_payload.get("_user_preferences", {})
    return [(f"{job.id}:{artifact}", AUTO_ARTIFACT_OPERATIONS[artifact])
            for artifact in preferences.get("auto_generate_artifacts", [])]
