"""过期租约恢复复用加锁读取的数据库时钟，不再单独读取 now()。"""

from datetime import timedelta

from sqlalchemy import event, func, select

from backend.core.ids import new_ulid
from backend.video_summary.infrastructure.persistence.job_repository import SqlJobRepository
from backend.video_summary.infrastructure.persistence.models import Job, JobAttempt

_OPERATION = "recover_clock_test"


def _record(engine):
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    return statements, lambda: event.remove(engine, "before_cursor_execute", record)


def _add_expired_job(mysql_sessions, *, workspace_id):
    job_id = new_ulid()
    with mysql_sessions.begin() as session:
        now = session.scalar(select(func.now()))
        session.add(Job(
            id=job_id, workspace_id=workspace_id, resource_type="video", resource_id=new_ulid(),
            operation=_OPERATION, status="running", request_payload={},
            attempt_count=1, max_attempts=3, claimed_by="stale-worker",
            lease_token="stale-token", lease_expires_at=now - timedelta(seconds=5),
        ))
        session.add(JobAttempt(
            id=new_ulid(), job_id=job_id, attempt_no=1, worker_id="stale-worker",
            lease_token="stale-token", started_at=now - timedelta(minutes=1),
            heartbeat_at=now - timedelta(minutes=1),
        ))
    return job_id


def test_recover_expired_leases_reads_clock_with_lock(stored_video, mysql_sessions):
    workspace, _series_id, _video_id = stored_video
    job_id = _add_expired_job(mysql_sessions, workspace_id=workspace.workspace_id)
    repository = SqlJobRepository(mysql_sessions)
    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        claim = repository.claim(
            worker_id="recover-clock", lease_seconds=60, operations=frozenset({"unrelated_recover_op"}),
        )
    finally:
        stop()

    assert claim is None
    selects = [item for item in statements if item.lstrip().upper().startswith("SELECT")]
    assert any(
        "now()" in item.lower() and "for update" in item.lower() and "jobs" in item.lower()
        for item in selects
    )
    assert not any(item.strip().lower().startswith("select now()") for item in statements)
    with mysql_sessions() as session:
        job = session.get(Job, job_id)
        assert job.status == "retrying" and job.claimed_by is None and job.lease_expires_at is None
        attempt = session.scalar(select(JobAttempt).where(JobAttempt.job_id == job_id))
        assert attempt.outcome == "lost_lease" and attempt.finished_at is not None
