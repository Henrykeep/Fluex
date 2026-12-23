"""批量状态无 job_id 时一次读取最新父任务、子任务与事件历史。"""

from sqlalchemy import event

from backend.api.adapters.job_status import durable_status
from backend.core.ids import new_ulid
from backend.video_summary.infrastructure.persistence.job_repository import SqlJobRepository
from backend.video_summary.infrastructure.persistence.models import Job, JobEvent

_OPERATION = "generate_series_batch"


def _record(engine):
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    return statements, lambda: event.remove(engine, "before_cursor_execute", record)


def _seed_batch(mysql_sessions, *, workspace_id, series_id, video_id, child_event=True):
    parent_id, child_id = new_ulid(), new_ulid()
    with mysql_sessions.begin() as session:
        session.add(Job(
            id=parent_id, workspace_id=workspace_id, resource_type="series", resource_id=series_id,
            operation=_OPERATION, status="waiting_children", request_payload={},
            attempt_count=1, max_attempts=3,
        ))
        session.add(Job(
            id=child_id, workspace_id=workspace_id, parent_job_id=parent_id, resource_type="video",
            resource_id=video_id, operation="generate_summary", status="running", request_payload={},
            attempt_count=1, max_attempts=3,
        ))
        session.add(JobEvent(
            id=new_ulid(), job_id=parent_id, sequence=1, stage="waiting_children", progress=0.0, detail="queued",
        ))
        if child_event:
            session.add(JobEvent(
                id=new_ulid(), job_id=child_id, sequence=1, stage="transcribe", progress=40.0, detail="child",
            ))
    return parent_id, child_id


def test_batch_status_without_job_id_reads_all_in_one_statement(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    parent_id, _child_id = _seed_batch(
        mysql_sessions, workspace_id=workspace.workspace_id, series_id=series_id, video_id=video_id,
    )
    repository = SqlJobRepository(mysql_sessions)
    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        snapshot = durable_status(
            repository, workspace_id=workspace.workspace_id, resource_id=series_id,
            operations=(_OPERATION,), batch=True,
        )
    finally:
        stop()

    selects = [item for item in statements if item.lstrip().upper().startswith(("SELECT", "WITH"))]
    assert len(selects) == 1
    assert "left outer join" in selects[0].lower() and "job_events" in selects[0].lower()
    assert snapshot["job_id"] == parent_id
    assert snapshot["status"] == "running"
    assert (snapshot["total"], snapshot["finished"]) == (1, 0)
    assert snapshot["progress"] == 40.0
    # 有运行中的子任务时，进度与阶段取自该子任务的最新事件，与拆分查询路径一致。
    assert snapshot["stage"] == "transcribe"
    assert snapshot["events"] == [{"status": "running", "stage": "transcribe", "detail": "child", "progress": 40.0}]


def test_batch_status_without_job_id_returns_parent_history_when_no_child_active(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    # 子任务保持运行中且无事件：不会被全局 worker 领取，也不会给 reconcile_series_batches
    # 留下可收尾的批次；同时没有活跃子任务历史，进度阶段回落到父任务自身的事件。
    parent_id, _child_id = _seed_batch(
        mysql_sessions, workspace_id=workspace.workspace_id, series_id=series_id, video_id=video_id,
        child_event=False,
    )
    repository = SqlJobRepository(mysql_sessions)
    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        snapshot = durable_status(
            repository, workspace_id=workspace.workspace_id, resource_id=series_id,
            operations=(_OPERATION,), batch=True,
        )
    finally:
        stop()

    selects = [item for item in statements if item.lstrip().upper().startswith(("SELECT", "WITH"))]
    assert len(selects) == 1
    assert snapshot["job_id"] == parent_id
    assert snapshot["status"] == "running"
    assert (snapshot["total"], snapshot["finished"]) == (1, 0)
    assert snapshot["progress"] == 0.0
    assert snapshot["detail"] == "已结束 0/1 个视频任务"
    assert snapshot["stage"] == "waiting_children"
    assert snapshot["events"] == [{"status": "running", "stage": "waiting_children", "detail": "queued", "progress": 0.0}]


def test_batch_status_without_job_id_is_idle_in_one_read(stored_video, mysql_sessions):
    workspace, _series_id, _video_id = stored_video
    repository = SqlJobRepository(mysql_sessions)
    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        snapshot = durable_status(
            repository, workspace_id=workspace.workspace_id, resource_id=new_ulid(),
            operations=(_OPERATION,), batch=True,
        )
    finally:
        stop()

    selects = [item for item in statements if item.lstrip().upper().startswith(("SELECT", "WITH"))]
    assert len(selects) == 1
    assert snapshot == {"status": "idle", "progress": None, "detail": None, "job_id": None}
