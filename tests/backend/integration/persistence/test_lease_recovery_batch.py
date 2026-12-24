"""过期租约恢复：尝试记录与事件序号各用一条批量查询取回。"""

from datetime import datetime, timedelta

from sqlalchemy import event, func, select

from backend.core.ids import new_ulid
from backend.video_summary.infrastructure.persistence.job_repository import SqlJobRepository
from backend.video_summary.infrastructure.persistence.models import Job, JobAttempt, JobEvent


def _record(engine):
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    return statements, lambda: event.remove(engine, "before_cursor_execute", record)


def _selects(statements):
    return [item for item in statements if item.lstrip().upper().startswith("SELECT")]


def _add_expired_job(mysql_sessions, *, workspace_id: str, status: str = "running",
                     attempt_count: int = 1, max_attempts: int = 3,
                     cancel_requested: bool = False, existing_sequence: int | None = None) -> str:
    job_id = new_ulid()
    with mysql_sessions.begin() as session:
        now = session.scalar(select(func.now()))
        session.add(Job(
            id=job_id, workspace_id=workspace_id, resource_type="video", resource_id=f"video-{job_id}",
            operation="generate_summary", status=status, request_payload={},
            attempt_count=attempt_count, max_attempts=max_attempts,
            claimed_by="worker-recovery", lease_token="token-recovery",
            lease_expires_at=now - timedelta(seconds=5),
            cancel_requested_at=now if cancel_requested else None,
        ))
        session.add(JobAttempt(
            id=new_ulid(), job_id=job_id, attempt_no=attempt_count,
            worker_id="worker-recovery", lease_token="token-recovery",
            started_at=now, heartbeat_at=now,
        ))
        if existing_sequence is not None:
            session.add(JobEvent(id=new_ulid(), job_id=job_id, sequence=existing_sequence,
                stage="started", progress=0.0))
    return job_id


def test_recover_expired_leases_batches_attempt_and_sequence_reads(stored_video, mysql_sessions):
    workspace, _series_id, _video_id = stored_video
    repository = SqlJobRepository(mysql_sessions)
    retry_id = _add_expired_job(mysql_sessions, workspace_id=workspace.workspace_id,
        attempt_count=1, max_attempts=3, existing_sequence=5)
    cancel_id = _add_expired_job(mysql_sessions, workspace_id=workspace.workspace_id,
        status="cancelling", cancel_requested=True)
    exhausted_id = _add_expired_job(mysql_sessions, workspace_id=workspace.workspace_id,
        attempt_count=3, max_attempts=3)

    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        repository.recover_expired_leases()
    finally:
        stop()

    selects = _selects(statements)
    # 尝试记录与事件序号各一条批量查询，替代逐任务各一条。
    assert len([item for item in selects if "FROM job_attempts" in item]) == 1
    assert len([item for item in selects if "FROM job_events" in item and "max(" in item.lower()]) == 1
    # 三条恢复路径各自生效。
    assert repository.get(retry_id).status == "retrying"
    assert repository.get(cancel_id).status == "cancelled"
    assert repository.get(exhausted_id).status == "failed"
    with mysql_sessions() as session:
        attempts = {
            attempt.job_id: attempt
            for attempt in session.scalars(
                select(JobAttempt).where(JobAttempt.job_id.in_([retry_id, cancel_id, exhausted_id]))
            ).all()
        }
        assert set(attempts) == {retry_id, cancel_id, exhausted_id}
        assert all(item.outcome == "lost_lease" and item.finished_at is not None for item in attempts.values())
    # 事件序号沿用已有 max(sequence)+1，无历史事件从 1 开始。
    retry_events = repository.events(retry_id, after_sequence=0, workspace_id=workspace.workspace_id)
    assert [item.sequence for item in retry_events] == [5, 6]
    cancel_events = repository.events(cancel_id, after_sequence=0, workspace_id=workspace.workspace_id)
    assert [item.sequence for item in cancel_events] == [1]
