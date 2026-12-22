"""系列批次收尾扫描复用语句内数据库时钟，空闲维护不再单独读取 now()。"""

from sqlalchemy import event, func

from backend.core.ids import new_ulid
from backend.video_summary.infrastructure.persistence.control_plane_repository import SqlControlPlaneRepository
from backend.video_summary.infrastructure.persistence.job_repository import SqlJobRepository
from backend.video_summary.infrastructure.persistence.models import Job


def _record(engine):
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    return statements, lambda: event.remove(engine, "before_cursor_execute", record)


def _workspace(mysql_sessions):
    return SqlControlPlaneRepository(mysql_sessions).create_workspace(
        owner_scope_id=f"reconcile-{new_ulid()}", title="Reconcile")


def _insert_batch(mysql_sessions, workspace_id):
    parent_id = new_ulid()
    with mysql_sessions.begin() as session:
        session.add(Job(
            id=parent_id, workspace_id=workspace_id, resource_type="series",
            resource_id=new_ulid(), operation="generate_series_batch",
            status="waiting_children", request_payload={},
            attempt_count=0, max_attempts=3,
        ))
        session.flush()
        session.add(Job(
            id=new_ulid(), workspace_id=workspace_id, parent_job_id=parent_id,
            resource_type="video", resource_id=new_ulid(),
            operation="generate_summary", status="succeeded",
            request_payload={}, attempt_count=1, max_attempts=3,
            finished_at=func.now(),
        ))
    return parent_id


def test_idle_reconcile_reads_clock_in_parent_scan(mysql_sessions):
    repository = SqlJobRepository(mysql_sessions)
    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        finalized = repository.reconcile_series_batches()
    finally:
        stop()

    selects = [item for item in statements if item.lstrip().upper().startswith("SELECT")]
    assert finalized == []
    assert len(selects) == 1
    assert "now()" in selects[0].lower()


def test_reconcile_finalizes_batch_with_scan_clock(mysql_sessions):
    workspace_id = _workspace(mysql_sessions)
    parent_id = _insert_batch(mysql_sessions, workspace_id)
    repository = SqlJobRepository(mysql_sessions)
    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        finalized = repository.reconcile_series_batches()
    finally:
        stop()

    selects = [item for item in statements if item.lstrip().upper().startswith("SELECT")]
    # 父任务扫描（内嵌 now()）+ 子任务读取 + 事件序号，不再有独立的 SELECT now()。
    assert len(selects) == 3
    assert any("now()" in item.lower() for item in selects)
    assert not any(item.strip().lower().startswith("select now()") for item in selects)
    assert finalized == [(parent_id, workspace_id)]
    with mysql_sessions() as session:
        parent = session.get(Job, parent_id)
        assert parent.status == "succeeded"
        assert parent.finished_at is not None
        assert parent.active_key is None
