"""Outbox 领取语句复用内嵌数据库时钟，空闲轮询不再单独读取 now()。"""

from sqlalchemy import event, func, insert, literal_column, select

from backend.core.ids import new_ulid
from backend.video_summary.infrastructure.persistence.control_plane_repository import SqlControlPlaneRepository
from backend.video_summary.infrastructure.persistence.models import OutboxEvent
from backend.video_summary.infrastructure.persistence.outbox_repository import SqlOutboxRepository


def _record(engine):
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    return statements, lambda: event.remove(engine, "before_cursor_execute", record)


def _insert_event(mysql_sessions, workspace_id, *, available_at, claimed_at=None, claim_token=None):
    event_id = new_ulid()
    with mysql_sessions.begin() as session:
        session.execute(insert(OutboxEvent).values(
            id=event_id, workspace_id=workspace_id, aggregate_type="video",
            aggregate_id=new_ulid(), event_type="test_event", payload={},
            available_at=available_at, claimed_at=claimed_at,
            claim_token=claim_token, attempt_count=0,
        ))
    return event_id


def test_claim_folds_database_clock_into_one_statement(mysql_sessions):
    workspace_id = SqlControlPlaneRepository(mysql_sessions).create_workspace(
        owner_scope_id=f"outbox-claim-{new_ulid()}", title="Outbox claim")
    due = _insert_event(mysql_sessions, workspace_id, available_at=func.now())
    expired = _insert_event(
        mysql_sessions, workspace_id, available_at=func.now(),
        claimed_at=func.timestampadd(literal_column("SECOND"), -120, func.now()),
        claim_token="stale",
    )
    # 租约仍有效的任务与尚未到可用时间的事件都不应被领取。
    _insert_event(mysql_sessions, workspace_id, available_at=func.now(),
                  claimed_at=func.now(), claim_token="live")
    _insert_event(mysql_sessions, workspace_id,
                  available_at=func.timestampadd(literal_column("SECOND"), 60, func.now()))

    repository = SqlOutboxRepository(mysql_sessions)
    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        claimed = repository.claim_batch(
            workspace_id=workspace_id, worker_id="worker",
            lease_seconds=60, max_attempts=5, limit=10,
        )
    finally:
        stop()

    selects = [item for item in statements if item.lstrip().upper().startswith("SELECT")]
    assert len(selects) == 1
    lowered = selects[0].lower()
    assert "now()" in lowered and "timestampadd" in lowered and "for update" in lowered
    assert {item.id for item in claimed} == {due, expired}

    with mysql_sessions() as session:
        rows = {row.id: row for row in session.scalars(
            select(OutboxEvent).where(OutboxEvent.id.in_([due, expired]))
        ).all()}
    assert set(rows) == {due, expired}
    for item in claimed:
        assert rows[item.id].claim_token == item.claim_token
        assert rows[item.id].claimed_at is not None
