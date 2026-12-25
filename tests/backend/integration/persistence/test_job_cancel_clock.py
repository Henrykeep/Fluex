"""取消请求复用加锁读取的数据库时钟，不再单独读取 now()。"""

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
        owner_scope_id=f"cancel-clock-{new_ulid()}", title="Cancel clock")


def _add_job(mysql_sessions, *, workspace_id, status, operation, resource_type="video",
             resource_id=None, parent_job_id=None):
    job_id = new_ulid()
    with mysql_sessions.begin() as session:
        session.add(Job(
            id=job_id, workspace_id=workspace_id, parent_job_id=parent_job_id,
            resource_type=resource_type, resource_id=resource_id or new_ulid(),
            operation=operation, status=status, request_payload={},
            attempt_count=0, max_attempts=3,
        ))
    return job_id


def test_request_cancel_reads_clock_with_job_lock(mysql_sessions):
    workspace_id = _workspace(mysql_sessions)
    job_id = _add_job(mysql_sessions, workspace_id=workspace_id,
                      status="running", operation="generate_summary")
    repository = SqlJobRepository(mysql_sessions)
    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        snapshot = repository.request_cancel(job_id)
    finally:
        stop()

    selects = [item for item in statements if item.lstrip().upper().startswith("SELECT")]
    assert any("now()" in item.lower() and "for update" in item.lower() for item in selects)
    assert not any(item.strip().lower().startswith("select now()") for item in selects)
    assert snapshot.cancel_requested is True and snapshot.status == "cancelling"
    with mysql_sessions() as session:
        stored = session.get(Job, job_id)
        assert stored.cancel_requested_at is not None and stored.status == "cancelling"


def test_request_cancel_series_reads_clock_with_parent_lock(mysql_sessions):
    workspace_id = _workspace(mysql_sessions)
    series_id = new_ulid()
    parent_id = _add_job(mysql_sessions, workspace_id=workspace_id, status="waiting_children",
                         operation="generate_series_batch", resource_type="series",
                         resource_id=series_id)
    child_id = _add_job(mysql_sessions, workspace_id=workspace_id, status="running",
                        operation="generate_summary", parent_job_id=parent_id)
    repository = SqlJobRepository(mysql_sessions)
    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        snapshots = repository.request_cancel_series_generation(
            workspace_id=workspace_id, series_id=series_id)
    finally:
        stop()

    selects = [item for item in statements if item.lstrip().upper().startswith("SELECT")]
    assert any("now()" in item.lower() and "for update" in item.lower() for item in selects)
    assert not any(item.strip().lower().startswith("select now()") for item in selects)
    assert {item.id for item in snapshots} == {parent_id, child_id}
    with mysql_sessions() as session:
        parent = session.get(Job, parent_id)
        child = session.get(Job, child_id)
        assert parent.status == "cancelling" and parent.cancel_requested_at is not None
        assert child.status == "cancelling" and child.cancel_requested_at is not None
        assert (parent.cancel_requested_at - child.cancel_requested_at).total_seconds() == 0
