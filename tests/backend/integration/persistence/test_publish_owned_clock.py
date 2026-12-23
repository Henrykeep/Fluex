"""内容发布复用加锁读取的数据库时钟，租约校验不再单独读取 now()。"""

from datetime import timedelta

import pytest
from sqlalchemy import event, func, select

from backend.core.ids import new_ulid
from backend.video_summary.infrastructure.persistence.current_content_repository import (
    ContentPublishError,
    SqlCurrentContentRepository,
)
from backend.video_summary.infrastructure.persistence.models import (
    Job,
    JobAttempt,
    JobContentStaging,
    JobEvent,
    Video,
)

_WORKER_ID = "worker-publish-clock"
_LEASE_TOKEN = "lease-publish-clock"
_PAYLOAD = {
    "transcript": {
        "language": "zh",
        "source_type": "asr",
        "segments": [{"start_ms": 0, "end_ms": 1_000, "text": "hello"}],
    },
    "summary": None,
}


def _record(engine):
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    return statements, lambda: event.remove(engine, "before_cursor_execute", record)


def _add_running_job(mysql_sessions, *, workspace_id, video_id, with_attempt=False):
    job_id = new_ulid()
    with mysql_sessions.begin() as session:
        now = session.scalar(select(func.now()))
        session.add(Job(
            id=job_id, workspace_id=workspace_id, resource_type="video", resource_id=video_id,
            operation="generate_summary", status="running", request_payload={},
            attempt_count=1 if with_attempt else 0, max_attempts=3, claimed_by=_WORKER_ID,
            lease_token=_LEASE_TOKEN, lease_expires_at=now + timedelta(minutes=5),
        ))
        if with_attempt:
            session.add(JobAttempt(
                id=new_ulid(), job_id=job_id, attempt_no=1, worker_id=_WORKER_ID,
                lease_token=_LEASE_TOKEN, started_at=now, heartbeat_at=now,
            ))
    return job_id


def _assert_clock_rides_on_job_lock(statements):
    selects = [item for item in statements if item.lstrip().upper().startswith("SELECT")]
    assert any("now()" in item.lower() and "for update" in item.lower() for item in selects)
    assert not any(item.strip().lower().startswith("select now()") for item in selects)


def test_stage_reads_clock_with_job_lock(stored_video, mysql_sessions):
    workspace, _series_id, video_id = stored_video
    job_id = _add_running_job(mysql_sessions, workspace_id=workspace.workspace_id, video_id=video_id)
    repository = SqlCurrentContentRepository(mysql_sessions)
    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        repository.stage(
            job_id=job_id, video_id=video_id, payload=_PAYLOAD,
            worker_id=_WORKER_ID, lease_token=_LEASE_TOKEN,
        )
    finally:
        stop()

    _assert_clock_rides_on_job_lock(statements)
    with mysql_sessions() as session:
        staged = session.get(JobContentStaging, job_id)
        assert staged is not None and staged.state == "ready" and staged.video_id == video_id


def test_publish_reads_clock_with_job_lock(stored_video, mysql_sessions):
    workspace, _series_id, video_id = stored_video
    job_id = _add_running_job(mysql_sessions, workspace_id=workspace.workspace_id, video_id=video_id)
    repository = SqlCurrentContentRepository(mysql_sessions)
    repository.stage(
        job_id=job_id, video_id=video_id, payload=_PAYLOAD,
        worker_id=_WORKER_ID, lease_token=_LEASE_TOKEN,
    )
    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        published = repository.publish(
            job_id=job_id, worker_id=_WORKER_ID, lease_token=_LEASE_TOKEN, finish_job=False,
        )
    finally:
        stop()

    _assert_clock_rides_on_job_lock(statements)
    assert published.video_id == video_id and published.content_version == 1
    with mysql_sessions() as session:
        assert session.get(Video, video_id).content_version == 1
        assert session.get(JobContentStaging, job_id).state == "published"


def test_publish_rejects_expired_lease_with_folded_clock(stored_video, mysql_sessions):
    workspace, _series_id, video_id = stored_video
    job_id = _add_running_job(mysql_sessions, workspace_id=workspace.workspace_id, video_id=video_id)
    repository = SqlCurrentContentRepository(mysql_sessions)
    repository.stage(
        job_id=job_id, video_id=video_id, payload=_PAYLOAD,
        worker_id=_WORKER_ID, lease_token=_LEASE_TOKEN,
    )
    with mysql_sessions.begin() as session:
        job = session.get(Job, job_id)
        job.lease_expires_at = session.scalar(select(func.now())) - timedelta(seconds=1)
    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        with pytest.raises(ContentPublishError, match="no longer owns the job lease"):
            repository.publish(
                job_id=job_id, worker_id=_WORKER_ID, lease_token=_LEASE_TOKEN, finish_job=False,
            )
    finally:
        stop()

    _assert_clock_rides_on_job_lock(statements)


def test_publish_finish_reuses_lock_clock(stored_video, mysql_sessions):
    workspace, _series_id, video_id = stored_video
    job_id = _add_running_job(
        mysql_sessions, workspace_id=workspace.workspace_id, video_id=video_id, with_attempt=True,
    )
    repository = SqlCurrentContentRepository(mysql_sessions)
    repository.stage(
        job_id=job_id, video_id=video_id, payload=_PAYLOAD,
        worker_id=_WORKER_ID, lease_token=_LEASE_TOKEN,
    )
    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        published = repository.publish(
            job_id=job_id, worker_id=_WORKER_ID, lease_token=_LEASE_TOKEN, finish_job=True,
        )
    finally:
        stop()

    _assert_clock_rides_on_job_lock(statements)
    assert published.content_version == 1
    with mysql_sessions() as session:
        job = session.get(Job, job_id)
        assert job.status == "succeeded" and job.finished_at is not None and job.lease_token is None
        assert session.get(JobContentStaging, job_id).state == "published"
        attempt = session.scalar(
            select(JobAttempt).where(JobAttempt.job_id == job_id, JobAttempt.attempt_no == 1)
        )
        assert attempt.outcome == "succeeded" and attempt.finished_at is not None
        event = session.scalar(
            select(JobEvent).where(JobEvent.job_id == job_id, JobEvent.stage == "succeeded")
        )
        assert event is not None and event.progress == 100.0
