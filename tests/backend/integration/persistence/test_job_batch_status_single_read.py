"""系列批量进度一次读取父任务、子任务与事件历史。"""

from sqlalchemy import event, func

from backend.api.adapters.job_status import durable_status
from backend.core.ids import new_ulid
from backend.video_summary.infrastructure.persistence.job_repository import SqlJobRepository
from backend.video_summary.infrastructure.persistence.models import Job, JobEvent


def _record(engine):
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    return statements, lambda: event.remove(engine, "before_cursor_execute", record)


def _add_job(session, *, workspace_id, resource_id, operation, status, parent_job_id=None):
    job = Job(
        id=new_ulid(), workspace_id=workspace_id, parent_job_id=parent_job_id,
        resource_type="video" if parent_job_id else "series", resource_id=resource_id,
        operation=operation, status=status, request_payload={},
        attempt_count=0, max_attempts=3, started_at=func.now(),
    )
    session.add(job)
    session.flush()
    return job.id


def _add_event(session, job_id, sequence, stage, progress):
    session.add(JobEvent(
        id=new_ulid(), job_id=job_id, sequence=sequence,
        stage=stage, progress=progress, detail=stage,
    ))


def test_batch_status_reads_jobs_and_events_in_one_statement(stored_video, mysql_sessions):
    workspace, series_id, _ = stored_video
    with mysql_sessions.begin() as session:
        parent_id = _add_job(
            session, workspace_id=workspace.workspace_id, resource_id=series_id,
            operation="generate_series_batch", status="waiting_children")
        done_id = _add_job(
            session, workspace_id=workspace.workspace_id, resource_id=new_ulid(),
            operation="generate_summary", status="succeeded", parent_job_id=parent_id)
        active_id = _add_job(
            session, workspace_id=workspace.workspace_id, resource_id=new_ulid(),
            operation="generate_summary", status="running", parent_job_id=parent_id)
        _add_event(session, parent_id, 1, "waiting_children", 0.0)
        _add_event(session, done_id, 1, "publish", 99.0)
        _add_event(session, active_id, 1, "transcribe", 40.0)
        _add_event(session, active_id, 2, "generate_ai_summary", None)

    repository = SqlJobRepository(mysql_sessions)
    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        snapshot = durable_status(
            repository, workspace_id=workspace.workspace_id, resource_id=series_id,
            operations=("generate_series_batch",), batch=True, job_id=parent_id,
        )
    finally:
        stop()

    selects = [item for item in statements if item.lstrip().upper().startswith("SELECT")]
    assert len(selects) == 1
    assert snapshot["job_id"] == parent_id
    assert snapshot["status"] == "running"
    assert snapshot["total"] == 2 and snapshot["finished"] == 1
    # succeeded 子任务按 100 计，active 子任务取历史最大进度 40。
    assert snapshot["progress"] == 70.0
    # 步骤历史取当前活跃子任务的历史，用于客户端恢复仍在进行的步骤。
    assert snapshot["stage"] == "generate_ai_summary"
    assert [step["stage"] for step in snapshot["events"]] == ["transcribe", "generate_ai_summary"]
