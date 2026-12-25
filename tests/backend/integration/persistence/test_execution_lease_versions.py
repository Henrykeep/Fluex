"""执行租约的内容版本校验：一次 IN 加锁取回全部待校验视频，而非逐视频加锁。"""

from datetime import timedelta

import pytest
from sqlalchemy import event, func, select

from backend.core.ids import new_ulid
from backend.video_summary.infrastructure.persistence.control_plane_repository import SqlControlPlaneRepository
from backend.video_summary.infrastructure.persistence.execution_context import (
    ContentVersionConflictError,
    bind_execution_claim,
    observe_video_version,
    require_execution_lease,
)
from backend.video_summary.infrastructure.persistence.job_repository import ClaimedJob
from backend.video_summary.infrastructure.persistence.models import Job, Video

_WORKER_ID = "worker-lease-versions"
_LEASE_TOKEN = "token-lease-versions"


def _record(engine):
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append((statement, parameters))

    event.listen(engine, "before_cursor_execute", record)
    return statements, lambda: event.remove(engine, "before_cursor_execute", record)


def _video_selects(statements):
    selects = [item for item in statements if item[0].lstrip().upper().startswith("SELECT")]
    return [item for item in selects if "FROM videos" in item[0]]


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


def _observe_current_versions(mysql_sessions, video_ids):
    with mysql_sessions() as session:
        versions = {
            video_id: session.scalar(
                select(Video.content_version).where(Video.id == video_id)
            )
            for video_id in video_ids
        }
    for video_id, version in versions.items():
        observe_video_version(video_id, version)
    return versions


def _three_videos(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    control = SqlControlPlaneRepository(mysql_sessions)
    extra_ids = [
        control.create_video(series_id=series_id, title=f"Extra {index}", source_kind="local")
        for index in range(2)
    ]
    return workspace, [video_id, *extra_ids]


def test_lease_version_check_locks_all_videos_in_one_select(stored_video, mysql_sessions):
    workspace, video_ids = _three_videos(stored_video, mysql_sessions)
    job_id = _add_running_job(
        mysql_sessions, workspace_id=workspace.workspace_id, video_id=video_ids[0])

    with bind_execution_claim(_claim(job_id, workspace.workspace_id, video_ids[0])):
        observed = _observe_current_versions(mysql_sessions, video_ids)
        statements, stop = _record(mysql_sessions.kw["bind"])
        try:
            with mysql_sessions.begin() as session:
                require_execution_lease(session, workspace.workspace_id)
        finally:
            stop()

    # 三个已观测视频合并为一次带 FOR UPDATE 的 IN 查询，参数覆盖全部视频。
    video_selects = _video_selects(statements)
    assert len(video_selects) == 1
    assert "for update" in video_selects[0][0].lower()
    parameters = video_selects[0][1]
    values = parameters.values() if hasattr(parameters, "values") else parameters
    assert sorted(values) == sorted(video_ids)


def test_lease_version_check_rejects_a_changed_version_in_one_select(stored_video, mysql_sessions):
    workspace, video_ids = _three_videos(stored_video, mysql_sessions)
    job_id = _add_running_job(
        mysql_sessions, workspace_id=workspace.workspace_id, video_id=video_ids[0])

    with bind_execution_claim(_claim(job_id, workspace.workspace_id, video_ids[0])):
        observed = _observe_current_versions(mysql_sessions, video_ids)
        observe_video_version(video_ids[-1], observed[video_ids[-1]] + 1, published=True)
        statements, stop = _record(mysql_sessions.kw["bind"])
        try:
            with mysql_sessions.begin() as session:
                with pytest.raises(ContentVersionConflictError):
                    require_execution_lease(session, workspace.workspace_id)
        finally:
            stop()

    assert len(_video_selects(statements)) == 1


def test_lease_version_check_rejects_a_missing_video(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    job_id = _add_running_job(mysql_sessions, workspace_id=workspace.workspace_id, video_id=video_id)

    with bind_execution_claim(_claim(job_id, workspace.workspace_id, video_id)):
        _observe_current_versions(mysql_sessions, [video_id])
        observe_video_version(new_ulid(), 0)
        statements, stop = _record(mysql_sessions.kw["bind"])
        try:
            with mysql_sessions.begin() as session:
                with pytest.raises(ContentVersionConflictError):
                    require_execution_lease(session, workspace.workspace_id)
        finally:
            stop()

    assert len(_video_selects(statements)) == 1


def test_lease_version_check_skips_the_query_without_observations(stored_video, mysql_sessions):
    workspace, _series_id, video_id = stored_video
    job_id = _add_running_job(mysql_sessions, workspace_id=workspace.workspace_id, video_id=video_id)

    with bind_execution_claim(_claim(job_id, workspace.workspace_id, video_id)):
        statements, stop = _record(mysql_sessions.kw["bind"])
        try:
            with mysql_sessions.begin() as session:
                require_execution_lease(session, workspace.workspace_id)
        finally:
            stop()

    assert _video_selects(statements) == []
