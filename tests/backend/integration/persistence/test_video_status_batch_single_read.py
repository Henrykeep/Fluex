"""系列内逐视频状态一次窗口查询取回。"""

from datetime import datetime, timedelta, timezone

from sqlalchemy import event

from backend.api.adapters.job_status import durable_status, durable_status_batch
from backend.core.ids import new_ulid
from backend.video_summary.infrastructure.persistence.control_plane_repository import SqlControlPlaneRepository
from backend.video_summary.infrastructure.persistence.job_repository import SqlJobRepository
from backend.video_summary.infrastructure.persistence.models import Job, JobEvent

_OPERATIONS = ("generate_summary", "generate_transcript", "process_agent_video")


def _record(engine):
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    return statements, lambda: event.remove(engine, "before_cursor_execute", record)


def _seed_job(mysql_sessions, *, workspace_id, resource_id, status, created_at, events,
              operation="generate_summary"):
    job_id = new_ulid()
    with mysql_sessions.begin() as session:
        session.add(Job(
            id=job_id, workspace_id=workspace_id, resource_type="video", resource_id=resource_id,
            operation=operation, status=status, request_payload={},
            attempt_count=1, max_attempts=3, created_at=created_at,
        ))
        for sequence, (stage, progress, detail) in enumerate(events, start=1):
            session.add(JobEvent(
                id=new_ulid(), job_id=job_id, sequence=sequence, stage=stage, progress=progress, detail=detail,
            ))
    return job_id


def test_video_statuses_for_many_resources_read_one_window_statement(stored_video, mysql_sessions):
    workspace, _series_id, _video_id = stored_video
    started = datetime.now(timezone.utc) - timedelta(minutes=5)
    first, second, missing = new_ulid(), new_ulid(), new_ulid()
    running_id = _seed_job(mysql_sessions, workspace_id=workspace.workspace_id, resource_id=first,
        status="running", created_at=started,
        events=[("transcribe", 40.0, "working"), ("summarize", 90.0, "almost")])
    # 同一资源更早的任务不应被选中。
    _seed_job(mysql_sessions, workspace_id=workspace.workspace_id, resource_id=first,
        status="queued", created_at=started - timedelta(minutes=1), events=[])
    done_id = _seed_job(mysql_sessions, workspace_id=workspace.workspace_id, resource_id=second,
        status="succeeded", created_at=started, events=[("publish", 100.0, "done")])
    repository = SqlJobRepository(mysql_sessions)

    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        statuses = durable_status_batch(repository, workspace_id=workspace.workspace_id,
            resource_ids=[first, second, missing], operations=_OPERATIONS)
    finally:
        stop()

    selects = [item for item in statements if item.lstrip().upper().startswith(("SELECT", "WITH"))]
    assert len(selects) == 1 and "row_number()" in selects[0].lower()
    assert statuses[first]["job_id"] == running_id
    assert (statuses[first]["status"], statuses[first]["progress"]) == ("running", 90.0)
    assert statuses[first]["events"] == [
        {"status": "running", "stage": "transcribe", "detail": "working", "progress": 40.0},
        {"status": "running", "stage": "summarize", "detail": "almost", "progress": 90.0},
    ]
    assert statuses[second]["job_id"] == done_id and statuses[second]["status"] == "succeeded"
    assert statuses[missing] == {"status": "idle", "progress": None, "detail": None, "job_id": None}
    # 批量快照与单资源读取逐字段一致。
    assert statuses[first] == durable_status(repository, workspace_id=workspace.workspace_id,
        resource_id=first, operations=_OPERATIONS)
    assert statuses[second] == durable_status(repository, workspace_id=workspace.workspace_id,
        resource_id=second, operations=_OPERATIONS)


def test_video_statuses_scope_by_workspace_and_operations(stored_video, mysql_sessions):
    workspace, _series_id, _video_id = stored_video
    resource = new_ulid()
    now = datetime.now(timezone.utc)
    other_workspace = SqlControlPlaneRepository(mysql_sessions).create_workspace(
        owner_scope_id=new_ulid(), title="Other")
    _seed_job(mysql_sessions, workspace_id=other_workspace, resource_id=resource,
        status="running", created_at=now, events=[])
    _seed_job(mysql_sessions, workspace_id=workspace.workspace_id, resource_id=resource,
        status="running", created_at=now, events=[], operation="generate_series_batch")
    repository = SqlJobRepository(mysql_sessions)

    statuses = durable_status_batch(repository, workspace_id=workspace.workspace_id,
        resource_ids=[resource], operations=_OPERATIONS)

    assert statuses[resource] == {"status": "idle", "progress": None, "detail": None, "job_id": None}


def test_empty_resource_list_reads_nothing(mysql_sessions):
    repository = SqlJobRepository(mysql_sessions)
    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        assert durable_status_batch(repository, workspace_id="workspace-1",
            resource_ids=[], operations=_OPERATIONS) == {}
    finally:
        stop()
    assert statements == []
