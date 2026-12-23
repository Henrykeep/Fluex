"""任务领取使用语句内数据库时钟，空轮询不再单独读取一次时钟。"""

from datetime import timedelta

from sqlalchemy import event, func, select

from backend.core.context import WorkspaceContext
from backend.core.ids import new_ulid
from backend.core.request_context import bind_workspace_context
from backend.video_summary.infrastructure.persistence.job_repository import SqlJobRepository
from backend.video_summary.infrastructure.persistence.models import Job, JobAttempt

_OPERATION = "__claim_clock_probe__"


def test_claim_embeds_database_clock_without_separate_read(mysql_sessions):
    repository = SqlJobRepository(mysql_sessions)
    statements = []
    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)
    engine = mysql_sessions.kw["bind"]
    event.listen(engine, "before_cursor_execute", record)
    try:
        # 探测操作没有真实队列，领取必然为空，只观察语句形态。
        claim = repository.claim(worker_id="clock-probe", lease_seconds=60,
            operations=frozenset({_OPERATION}))
    finally:
        event.remove(engine, "before_cursor_execute", record)

    assert claim is None
    selects = [item for item in statements if item.strip().upper().startswith("SELECT")]
    # 空轮询只有一条领取 SELECT：数据库时钟内嵌其中，且不再附带过期租约恢复扫描。
    assert len(selects) == 1
    assert "jobs.available_at <=" in selects[0].lower() and "skip locked" in selects[0].lower()
    assert "now()" in selects[0].lower()
    assert not any(item.strip().lower().startswith("select now()") for item in statements)


def test_expired_lease_is_recovered_and_reclaimed(stored_video, mysql_sessions):
    workspace, _, video_id = stored_video
    context = WorkspaceContext(workspace.workspace_id, new_ulid(), new_ulid())
    repository = SqlJobRepository(mysql_sessions)
    with bind_workspace_context(context):
        submitted = repository.submit(
            workspace_id=context.workspace_id, resource_type="video", resource_id=video_id,
            operation=_OPERATION, request_payload={}, active_key=f"{_OPERATION}:{video_id}",
            idempotency_scope_id=None, idempotency_key=None,
        )
    first = repository.claim(worker_id="probe-worker", lease_seconds=60,
        operations=frozenset({_OPERATION}))
    assert first is not None and first.id == submitted.id
    with mysql_sessions.begin() as session:
        job = session.get(Job, submitted.id)
        job.lease_expires_at = session.scalar(select(func.now())) - timedelta(seconds=1)

    # 过期恢复已移出领取路径，由维护循环显式调用后再领取。
    repository.recover_expired_leases()
    second = repository.claim(worker_id="probe-worker-2", lease_seconds=60,
        operations=frozenset({_OPERATION}))

    assert second is not None and second.id == submitted.id and second.attempt_no == 2
    with mysql_sessions() as session:
        attempt = session.scalar(select(JobAttempt).where(
            JobAttempt.job_id == submitted.id, JobAttempt.attempt_no == 1))
        assert attempt is not None and attempt.outcome == "lost_lease"
