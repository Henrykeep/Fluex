"""进度上报的所有权读取自带数据库时钟，不再单独查询。"""

from sqlalchemy import event

from backend.core.context import WorkspaceContext
from backend.core.ids import new_ulid
from backend.core.request_context import bind_workspace_context
from backend.video_summary.infrastructure.persistence.job_repository import SqlJobRepository

_OPERATION = "__progress_clock_probe__"


def test_append_progress_reads_clock_with_ownership(stored_video, mysql_sessions):
    workspace, _, video_id = stored_video
    context = WorkspaceContext(workspace.workspace_id, new_ulid(), new_ulid())
    repository = SqlJobRepository(mysql_sessions)
    with bind_workspace_context(context):
        submitted = repository.submit(
            workspace_id=context.workspace_id, resource_type="video", resource_id=video_id,
            operation=_OPERATION, request_payload={}, active_key=f"{_OPERATION}:{video_id}",
            idempotency_scope_id=None, idempotency_key=None,
        )
    claim = repository.claim(worker_id="progress-worker", lease_seconds=60,
        operations=frozenset({_OPERATION}))
    assert claim is not None and claim.id == submitted.id

    statements = []
    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)
    engine = mysql_sessions.kw["bind"]
    event.listen(engine, "before_cursor_execute", record)
    try:
        repository.append_progress(claim, stage="probe", progress=50.0, detail="probe")
    finally:
        event.remove(engine, "before_cursor_execute", record)

    selects = [item for item in statements if item.strip().upper().startswith("SELECT")]
    # 所有权查询一次取回 now() 与下一条事件序号；基线会再单独查询 MAX(sequence)。
    assert len(selects) == 1
    assert "now()" in selects[0].lower() and "for update" in selects[0].lower()
    assert "max(" in selects[0].lower() and "job_events" in selects[0].lower()
    events = repository.events(claim.id, after_sequence=0)
    # 提交与领取已各写入一条事件，进度事件序号在锁内继续递增。
    assert [event.sequence for event in events] == [1, 2, 3]
    assert events[-1].stage == "probe" and events[-1].progress == 50.0
