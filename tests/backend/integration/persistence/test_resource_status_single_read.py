"""资源最新任务的状态快照一次读取任务与事件历史。"""

from sqlalchemy import event

from backend.api.adapters.job_status import durable_status
from backend.core.ids import new_ulid
from backend.video_summary.infrastructure.persistence.job_repository import SqlJobRepository

_OPERATION = "test_status_single_read"


def _record(engine):
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    return statements, lambda: event.remove(engine, "before_cursor_execute", record)


def test_latest_job_status_reads_job_and_events_once(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    repository = SqlJobRepository(mysql_sessions)
    submitted = repository.submit(
        workspace_id=workspace.workspace_id, resource_type="video", resource_id=video_id,
        operation=_OPERATION, request_payload={"series_id": series_id},
        active_key=f"status:{video_id}", idempotency_scope_id=None, idempotency_key=None,
    )
    claim = repository.claim(worker_id="status-reader", lease_seconds=60, operations=frozenset({_OPERATION}))
    repository.append_progress(claim, stage="transcribe", progress=42, detail="Recognising")

    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        snapshot = durable_status(
            repository, workspace_id=workspace.workspace_id, resource_id=video_id, operations=(_OPERATION,),
        )
    finally:
        stop()

    selects = [item for item in statements if item.lstrip().upper().startswith("SELECT")]
    assert len(selects) == 1
    assert "left outer join" in selects[0].lower() and "job_events" in selects[0].lower()
    assert snapshot["job_id"] == submitted.id
    assert snapshot["status"] == "running"
    assert snapshot["progress"] == 42
    assert [item["stage"] for item in snapshot["events"]] == ["queued", "claimed", "transcribe"]


def test_missing_resource_status_is_idle_in_one_read(stored_video, mysql_sessions):
    workspace, _series_id, _video_id = stored_video
    repository = SqlJobRepository(mysql_sessions)
    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        snapshot = durable_status(
            repository, workspace_id=workspace.workspace_id, resource_id=new_ulid(), operations=(_OPERATION,),
        )
    finally:
        stop()

    selects = [item for item in statements if item.lstrip().upper().startswith("SELECT")]
    assert len(selects) == 1
    assert snapshot == {"status": "idle", "progress": None, "detail": None, "job_id": None}
