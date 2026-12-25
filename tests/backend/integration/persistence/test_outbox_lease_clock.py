"""Outbox 交付确认与失败释放一次写回，释放时不再单独读取时钟。"""

import dataclasses

import pytest
from sqlalchemy import event, func, select

from backend.core.ids import new_ulid
from backend.video_summary.infrastructure.persistence.control_plane_repository import SqlControlPlaneRepository
from backend.video_summary.infrastructure.persistence.models import OutboxEvent
from backend.video_summary.infrastructure.persistence.outbox_repository import (
    ClaimedOutboxEvent,
    OutboxRetryPolicy,
    SqlOutboxRepository,
)


def _claimed_event(mysql_sessions, *, attempt_count: int = 0) -> ClaimedOutboxEvent:
    workspace_id = SqlControlPlaneRepository(mysql_sessions).create_workspace(
        owner_scope_id=f"outbox-{new_ulid()}", title="Outbox")
    event_id = new_ulid()
    with mysql_sessions.begin() as session:
        session.add(OutboxEvent(
            id=event_id, workspace_id=workspace_id, aggregate_type="video",
            aggregate_id=new_ulid(), event_type="test_event", payload={},
            claimed_at=func.now(), claim_token="token", attempt_count=attempt_count,
        ))
    return ClaimedOutboxEvent(
        id=event_id, workspace_id=workspace_id, claim_token="token",
        event_type="test_event", aggregate_type="video", aggregate_id="aggregate",
        payload={}, attempt_count=attempt_count,
    )


def _record(engine):
    statements = []
    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)
    event.listen(engine, "before_cursor_execute", record)
    return statements, lambda: event.remove(engine, "before_cursor_execute", record)


def test_confirm_delivered_is_one_statement(mysql_sessions):
    claimed = _claimed_event(mysql_sessions)
    repository = SqlOutboxRepository(mysql_sessions)
    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        repository.confirm_delivered(claimed)
    finally:
        stop()

    assert len(statements) == 1 and statements[0].lstrip().upper().startswith("UPDATE")
    with mysql_sessions() as session:
        row = session.get(OutboxEvent, claimed.id)
        assert row.delivered_at is not None and row.claimed_at is None and row.claim_token is None
    with pytest.raises(RuntimeError):
        repository.confirm_delivered(claimed)


def test_confirm_delivered_rejects_wrong_token_without_touching_row(mysql_sessions):
    claimed = _claimed_event(mysql_sessions)
    stale = dataclasses.replace(claimed, claim_token="stale-token")
    repository = SqlOutboxRepository(mysql_sessions)
    with pytest.raises(RuntimeError):
        repository.confirm_delivered(stale)
    with mysql_sessions() as session:
        row = session.get(OutboxEvent, claimed.id)
        assert row.delivered_at is None and row.claim_token == "token"


def test_confirm_delivered_batch_confirms_all_events_in_one_statement(mysql_sessions):
    claimed = [_claimed_event(mysql_sessions) for _ in range(3)]
    repository = SqlOutboxRepository(mysql_sessions)
    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        repository.confirm_delivered_batch(claimed)
    finally:
        stop()

    assert len(statements) == 1 and statements[0].lstrip().upper().startswith("UPDATE")
    with mysql_sessions() as session:
        rows = [session.get(OutboxEvent, event.id) for event in claimed]
    assert all(row.delivered_at is not None and row.claimed_at is None and row.claim_token is None
        for row in rows)
    with pytest.raises(RuntimeError):
        repository.confirm_delivered_batch(claimed)


def test_confirm_delivered_batch_rolls_back_when_any_lease_is_stale(mysql_sessions):
    first = _claimed_event(mysql_sessions)
    second = _claimed_event(mysql_sessions)
    stale = dataclasses.replace(second, claim_token="stale-token")
    repository = SqlOutboxRepository(mysql_sessions)
    with pytest.raises(RuntimeError):
        repository.confirm_delivered_batch([first, stale])

    with mysql_sessions() as session:
        rows = {event.id: session.get(OutboxEvent, event.id) for event in (first, second)}
    assert rows[first.id].delivered_at is None and rows[first.id].claim_token == "token"
    assert rows[second.id].delivered_at is None and rows[second.id].claim_token == "token"


def test_release_failed_reads_clock_with_lease_row(mysql_sessions):
    claimed = _claimed_event(mysql_sessions)
    repository = SqlOutboxRepository(mysql_sessions)
    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        dead_lettered = repository.release_failed(
            claimed, failure_detail="boom",
            retry_policy=OutboxRetryPolicy(max_attempts=2, initial_delay_seconds=5, max_delay_seconds=60),
        )
    finally:
        stop()

    assert dead_lettered is False
    selects = [item for item in statements if item.lstrip().upper().startswith("SELECT")]
    assert len(selects) == 1
    assert "now()" in selects[0].lower() and "for update" in selects[0].lower()
    with mysql_sessions() as session:
        row = session.get(OutboxEvent, claimed.id)
        assert row.attempt_count == 1 and row.claimed_at is None and row.claim_token is None
        assert row.last_error == "boom" and row.dead_lettered_at is None
        assert row.available_at > session.scalar(select(func.now()))


def test_release_failed_dead_letters_when_attempts_exhausted(mysql_sessions):
    claimed = _claimed_event(mysql_sessions, attempt_count=1)
    repository = SqlOutboxRepository(mysql_sessions)

    dead_lettered = repository.release_failed(
        claimed, failure_detail="boom",
        retry_policy=OutboxRetryPolicy(max_attempts=2, initial_delay_seconds=5, max_delay_seconds=60),
    )

    assert dead_lettered is True
    with mysql_sessions() as session:
        row = session.get(OutboxEvent, claimed.id)
        assert row.attempt_count == 2 and row.dead_lettered_at is not None
