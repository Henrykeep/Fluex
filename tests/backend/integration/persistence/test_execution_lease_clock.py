"""执行租约校验复用加锁读取的数据库时钟，不再单独读取 now()。"""

from datetime import timedelta

import pytest
from sqlalchemy import event, func, select

from backend.core.ids import new_ulid
from backend.video_summary.infrastructure.persistence.execution_context import (
    JobLeaseLostError,
    bind_execution_claim,
    require_execution_lease,
)
from backend.video_summary.infrastructure.persistence.job_repository import ClaimedJob
from backend.video_summary.infrastructure.persistence.models import Job

_WORKER_ID = "worker-lease-clock"
_LEASE_TOKEN = "token-lease-clock"


def _record(engine):
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    return statements, lambda: event.remove(engine, "before_cursor_execute", record)


def _add_running_job(mysql_sessions, *, workspace_id, video_id):
    job_id = new_ulid()
    with mysql_sessions.begin() as session:
        now = session.scalar(select(func.now()))
        session.add(Job(
            id=job_id, workspace_id=workspace_id, resource_type="video", resource_id=video_id,
            operation="generate_summary", status="running", request_payload={},
            attempt_count=1, max_attempts=3, claimed_by=_WORKER_ID,
            lease_token=_LEASE_TOKEN, lease_expires_at=now + timedelta(minutes=5),
        ))
    return job_id


def _claim(job_id, workspace_id, video_id):
    return ClaimedJob(
        id=job_id, workspace_id=workspace_id, resource_type="video", resource_id=video_id,
        operation="generate_summary", request_payload={}, attempt_no=1,
        worker_id=_WORKER_ID, lease_token=_LEASE_TOKEN,
        lease_expires_at=None,
    )


def _assert_clock_rides_on_job_lock(statements):
    selects = [item for item in statements if item.lstrip().upper().startswith("SELECT")]
    assert any("now()" in item.lower() and "for update" in item.lower() for item in selects)
    assert not any(item.strip().lower().startswith("select now()") for item in selects)


def test_lease_check_reads_clock_with_job_lock(stored_video, mysql_sessions):
    workspace, _series_id, video_id = stored_video
    job_id = _add_running_job(mysql_sessions, workspace_id=workspace.workspace_id, video_id=video_id)
    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        with bind_execution_claim(_claim(job_id, workspace.workspace_id, video_id)), mysql_sessions.begin() as session:
            require_execution_lease(session, workspace.workspace_id)
    finally:
        stop()

    _assert_clock_rides_on_job_lock(statements)


def test_lease_check_uses_folded_clock_for_expiry(stored_video, mysql_sessions):
    workspace, _series_id, video_id = stored_video
    job_id = _add_running_job(mysql_sessions, workspace_id=workspace.workspace_id, video_id=video_id)
    with mysql_sessions.begin() as session:
        job = session.get(Job, job_id)
        job.lease_expires_at = session.scalar(select(func.now())) - timedelta(seconds=1)
    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        with bind_execution_claim(_claim(job_id, workspace.workspace_id, video_id)):
            with mysql_sessions.begin() as session:
                with pytest.raises(JobLeaseLostError):
                    require_execution_lease(session, workspace.workspace_id)
    finally:
        stop()

    _assert_clock_rides_on_job_lock(statements)
