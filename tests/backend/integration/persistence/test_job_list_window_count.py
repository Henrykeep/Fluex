"""任务列表用窗口计数一次取回总数与当前页。"""

from sqlalchemy import event

from backend.core.context import WorkspaceContext
from backend.core.ids import new_ulid
from backend.core.request_context import bind_workspace_context
from backend.video_summary.infrastructure.persistence.control_plane_repository import SqlControlPlaneRepository
from backend.video_summary.infrastructure.persistence.job_repository import SqlJobRepository


def test_list_jobs_reads_total_and_page_in_one_statement(stored_video, mysql_sessions):
    workspace, series_id, _ = stored_video
    control = SqlControlPlaneRepository(mysql_sessions)
    # 同一视频同一操作会被 active 去重，因此每个任务各用一个视频。
    video_ids = [control.create_video(series_id=series_id, title=f"Video {index}", source_kind="local") for index in range(3)]
    context = WorkspaceContext(workspace.workspace_id, new_ulid(), new_ulid())
    repository = SqlJobRepository(mysql_sessions)
    with bind_workspace_context(context):
        for video_id in video_ids:
            repository.submit(
                workspace_id=context.workspace_id, resource_type="video", resource_id=video_id,
                operation="generate_summary", request_payload={},
                active_key=f"list:{video_id}", idempotency_scope_id=None, idempotency_key=None,
            )
    statements = []
    def record(conn, cursor, statement, parameters, context_, executemany):
        statements.append(statement)
    engine = mysql_sessions.kw["bind"]
    event.listen(engine, "before_cursor_execute", record)
    try:
        page = repository.list_jobs(workspace_id=context.workspace_id, actor_id=context.actor_id, limit=2)
    finally:
        event.remove(engine, "before_cursor_execute", record)

    assert page["total"] == 3
    assert len(page["items"]) == 2
    assert len([item for item in statements if item.lstrip().upper().startswith("SELECT")]) == 1

    second = repository.list_jobs(workspace_id=context.workspace_id, actor_id=context.actor_id, limit=2, offset=2)
    assert second["total"] == 3 and len(second["items"]) == 1
    beyond = repository.list_jobs(workspace_id=context.workspace_id, actor_id=context.actor_id, limit=2, offset=50)
    assert beyond == {"total": 3, "items": []}
    other_actor = repository.list_jobs(workspace_id=context.workspace_id, actor_id=new_ulid(), limit=2)
    assert other_actor == {"total": 0, "items": []}
