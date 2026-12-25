"""系列批量派发一次事务提交全部视频子任务。"""

import asyncio
import shutil
from datetime import timedelta
from pathlib import Path

from sqlalchemy import event, func, select

from backend.core.context import WorkspaceContext
from backend.core.ids import new_ulid
from backend.core.request_context import bind_workspace_context
from backend.local.composition import build_local_container
from backend.video_summary.infrastructure.persistence.job_repository import ClaimedJob, SqlJobRepository
from backend.video_summary.infrastructure.persistence.job_worker import SqlJobProgressReporter
from backend.video_summary.infrastructure.persistence.models import (
    ExternalMediaReference,
    IdempotencyKey,
    Job,
    JobAttempt,
    Video,
)


def _add_local_videos(mysql_sessions, tmp_path, series_id, count):
    ids = []
    with mysql_sessions.begin() as session:
        for index in range(count):
            video_id = new_ulid()
            source = tmp_path / f"source-{video_id}.mp4"
            source.write_bytes(b"test video")
            session.add(Video(id=video_id, series_id=series_id, title=f"Video {index}", source_kind="local"))
            session.flush()
            session.add(ExternalMediaReference(video_id=video_id, source_path=str(source)))
            ids.append(video_id)
    return ids


def _add_parent_job(mysql_sessions, workspace_id, series_id, *, active_key):
    parent_id = new_ulid()
    with mysql_sessions.begin() as session:
        session.add(Job(id=parent_id, workspace_id=workspace_id, resource_type="series",
                        resource_id=series_id, operation="generate_series_batch", status="queued",
                        request_payload={"processing_mode": "summary"}, active_key=active_key))
    return parent_id


def _claim_parent(mysql_sessions, parent_id, workspace_id, *, worker_id):
    """直接给指定父任务建租约，避免和库里其他遗留的批量任务争抢 claim。"""
    token = new_ulid()
    with mysql_sessions.begin() as session:
        job = session.get(Job, parent_id, with_for_update=True)
        now = session.execute(select(func.now())).scalar()
        job.status = "running"
        job.attempt_count += 1
        job.claimed_by = worker_id
        job.lease_token = token
        job.lease_expires_at = now + timedelta(seconds=120)
        job.started_at = job.started_at or now
        session.add(JobAttempt(id=new_ulid(), job_id=parent_id, attempt_no=job.attempt_count,
                               worker_id=worker_id, lease_token=token, started_at=now, heartbeat_at=now))
        return ClaimedJob(
            id=job.id,
            workspace_id=workspace_id,
            resource_type=job.resource_type,
            resource_id=job.resource_id,
            operation=job.operation,
            request_payload=dict(job.request_payload),
            attempt_no=job.attempt_count,
            worker_id=worker_id,
            lease_token=token,
            lease_expires_at=job.lease_expires_at,
        )


def _child_payload(series_id, video_id):
    return {
        "series_id": series_id,
        "video_id": video_id,
        "processing_mode": "summary",
        "transcript_enhancement_enabled": None,
        "use_saved_manual_transcript": True,
    }


def _statement_recorder(engine):
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append((statement, executemany))

    event.listen(engine, "before_cursor_execute", record)
    return statements, lambda: event.remove(engine, "before_cursor_execute", record)


def _release_jobs(mysql_sessions, workspace_id):
    """把本测试留下的活动任务置为终态，避免后续测试的 worker 领取执行。"""
    with mysql_sessions.begin() as session:
        for job in session.scalars(select(Job).where(Job.workspace_id == workspace_id)).all():
            if job.status in {"queued", "retrying", "running", "cancelling", "waiting_children"}:
                job.status = "cancelled"
                job.active_key = None
                job.lease_expires_at = None


def test_series_dispatch_creates_all_children_in_one_batch(stored_video, mysql_sessions, tmp_path):
    workspace, series_id, video_id = stored_video
    video_ids = [video_id] + _add_local_videos(mysql_sessions, tmp_path, series_id, 5)
    (tmp_path / "config").mkdir()
    shutil.copyfile(Path(__file__).resolve().parents[4] / "config/settings.toml.example",
                    tmp_path / "config/settings.toml.example")
    container = build_local_container(tmp_path, workspace=workspace)
    repository = container.job_repository
    context = container.context_provider.get_context(request_id="batch-dispatch")
    handler = container.workspace_services_provider.get_services(context).job_operation_handlers["generate_series_batch"]
    parent_id = _add_parent_job(mysql_sessions, workspace.workspace_id, series_id,
                                active_key="batch-dispatch:" + new_ulid())
    claim = _claim_parent(mysql_sessions, parent_id, workspace.workspace_id, worker_id="batch-dispatch")

    statements, stop = _statement_recorder(mysql_sessions.kw["bind"])
    try:
        with bind_workspace_context(context):
            assert asyncio.run(handler(claim, SqlJobProgressReporter(repository, claim))) is False
    finally:
        stop()
        container.model_http_client.close()
        _release_jobs(mysql_sessions, workspace.workspace_id)

    children = repository.children(parent_id, workspace_id=workspace.workspace_id)
    assert len(children) == 6
    assert {child.resource_id for child in children} == set(video_ids)
    assert {child.operation for child in children} == {"generate_summary"}
    with mysql_sessions() as session:
        rows = session.scalars(select(Job).where(Job.parent_job_id == parent_id)).all()
    for row in rows:
        estimate = row.request_payload["_usage_estimate"]
        assert estimate["units"] == 1
        assert estimate["operation"] == "generate_summary"
        assert estimate["transcript_available"] is False
        assert row.request_payload["_execution_context"]["actor_id"] == context.actor_id
        assert row.request_payload["use_saved_manual_transcript"] is True
    # 三张表各只走一次 executemany，语句数不随视频数线性增长。
    def bulk_inserts(table):
        return [statement for statement, executemany in statements
                if executemany and statement.startswith(f"INSERT INTO {table}")]

    assert len(bulk_inserts("jobs")) == 1
    assert len(bulk_inserts("job_events")) == 1
    assert len(bulk_inserts("idempotency_keys")) == 1
    assert len([statement for statement, executemany in statements
                if not executemany and statement.startswith("INSERT INTO jobs")]) == 0
    # 进度事件仍按视频数上报，但提交本身已固定为常数条语句；旧逐任务路径 6 个视频约 60+ 条。
    assert len(statements) <= 45


def test_series_child_submission_reuses_children_and_skips_active_or_conflicting(
        stored_video, mysql_sessions, tmp_path):
    workspace, series_id, video_id = stored_video
    other_video = _add_local_videos(mysql_sessions, tmp_path, series_id, 1)[0]
    repository = SqlJobRepository(mysql_sessions)
    parent_id = _add_parent_job(mysql_sessions, workspace.workspace_id, series_id,
                                active_key="replay:" + new_ulid())
    claim = _claim_parent(mysql_sessions, parent_id, workspace.workspace_id, worker_id="replay")
    children = [(video_id, "generate_summary", _child_payload(series_id, video_id))]
    context = WorkspaceContext(workspace_id=workspace.workspace_id, actor_id="replay", request_id="replay")

    try:
        with bind_workspace_context(context):
            first = repository.submit_series_children(parent_claim=claim, children=children)
            replay = repository.submit_series_children(parent_claim=claim, children=children)
            with mysql_sessions.begin() as session:
                session.scalar(select(IdempotencyKey).where(
                    IdempotencyKey.key == f"{video_id}:generate_summary")).request_hash = "bogus"
            conflicting = repository.submit_series_children(parent_claim=claim, children=children)

        assert [result.created for result in first] == [True]
        assert [result.created for result in replay] == [False]
        assert [result.created for result in conflicting] == [False]
        assert len(repository.children(parent_id, workspace_id=workspace.workspace_id)) == 1

        with mysql_sessions.begin() as session:
            session.add(Job(id=new_ulid(), workspace_id=workspace.workspace_id, resource_type="video",
                            resource_id=other_video, operation="generate_summary", status="running",
                            request_payload={}))
        with bind_workspace_context(context):
            skipped = repository.submit_series_children(
                parent_claim=claim,
                children=[(other_video, "generate_summary", _child_payload(series_id, other_video))],
            )
        assert [result.created for result in skipped] == [False]
        assert len(repository.children(parent_id, workspace_id=workspace.workspace_id)) == 1
    finally:
        _release_jobs(mysql_sessions, workspace.workspace_id)


def test_series_child_submission_skips_everything_when_parent_is_cancelled(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    repository = SqlJobRepository(mysql_sessions)
    parent_id = _add_parent_job(mysql_sessions, workspace.workspace_id, series_id,
                                active_key="cancelled:" + new_ulid())
    claim = _claim_parent(mysql_sessions, parent_id, workspace.workspace_id, worker_id="cancelled")
    with mysql_sessions.begin() as session:
        session.get(Job, parent_id).cancel_requested_at = session.execute(
            select(Job.created_at).where(Job.id == parent_id)).scalar()
    context = WorkspaceContext(workspace_id=workspace.workspace_id, actor_id="cancelled", request_id="cancelled")

    try:
        with bind_workspace_context(context):
            results = repository.submit_series_children(
                parent_claim=claim,
                children=[(video_id, "generate_summary", _child_payload(series_id, video_id))],
            )

        assert [result.created for result in results] == [False]
        assert repository.children(parent_id, workspace_id=workspace.workspace_id) == []
    finally:
        _release_jobs(mysql_sessions, workspace.workspace_id)
