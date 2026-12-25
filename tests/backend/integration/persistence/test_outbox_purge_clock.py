"""Outbox 清理复用删除语句内的数据库时钟，不再单独读取 now()。"""

from datetime import timedelta

from sqlalchemy import event, func, select

from backend.core.ids import new_ulid
from backend.video_summary.infrastructure.persistence.models import OutboxEvent
from backend.video_summary.infrastructure.persistence.outbox_repository import SqlOutboxRepository


def _record(engine):
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    return statements, lambda: event.remove(engine, "before_cursor_execute", record)


def _add_delivered(mysql_sessions, *, workspace_id, age):
    event_id = new_ulid()
    with mysql_sessions.begin() as session:
        now = session.scalar(select(func.now()))
        session.add(OutboxEvent(
            id=event_id, workspace_id=workspace_id, aggregate_type="video_content",
            aggregate_id=new_ulid(), event_type="content_published", payload={},
            attempt_count=1, delivered_at=now - age,
        ))
    return event_id


def test_purge_delivered_reads_clock_in_delete(stored_video, mysql_sessions):
    workspace, _series_id, _video_id = stored_video
    old_id = _add_delivered(mysql_sessions, workspace_id=workspace.workspace_id, age=timedelta(days=2))
    fresh_id = _add_delivered(mysql_sessions, workspace_id=workspace.workspace_id, age=timedelta(hours=1))
    repository = SqlOutboxRepository(mysql_sessions)
    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        removed = repository.purge_delivered(retention=timedelta(days=1))
    finally:
        stop()

    assert removed >= 1
    deletes = [item for item in statements if item.lstrip().upper().startswith("DELETE")]
    assert len(deletes) == 1
    assert "timestampadd" in deletes[0].lower() and "now()" in deletes[0].lower()
    assert not any(item.strip().lower().startswith("select now()") for item in statements)
    with mysql_sessions() as session:
        assert session.get(OutboxEvent, old_id) is None
        assert session.get(OutboxEvent, fresh_id) is not None
