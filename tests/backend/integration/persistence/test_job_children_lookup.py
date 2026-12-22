"""父任务与子任务一次读取，用于系列批量进度轮询。"""

from sqlalchemy import event

from backend.core.ids import new_ulid
from backend.video_summary.infrastructure.persistence.control_plane_repository import SqlControlPlaneRepository
from backend.video_summary.infrastructure.persistence.job_repository import SqlJobRepository


def test_get_with_children_reads_parent_and_children_in_one_statement(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    repository = SqlJobRepository(mysql_sessions)
    parent = repository.submit(
        workspace_id=workspace.workspace_id, resource_type="series", resource_id=series_id,
        operation="generate_series_batch", request_payload={"series_id": series_id},
        active_key=f"batch:{series_id}", idempotency_scope_id=None, idempotency_key=None,
    )
    for index in range(2):
        repository.submit(
            workspace_id=workspace.workspace_id, resource_type="video", resource_id=video_id,
            operation="generate_summary", request_payload={"series_id": series_id},
            active_key=f"child:{index}:{video_id}", idempotency_scope_id=parent.id,
            idempotency_key=f"child-{index}", parent_job_id=parent.id,
        )
    statements = []
    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)
    engine = mysql_sessions.kw["bind"]
    event.listen(engine, "before_cursor_execute", record)
    try:
        job, children = repository.get_with_children(parent.id, workspace_id=workspace.workspace_id)
    finally:
        event.remove(engine, "before_cursor_execute", record)

    assert job is not None and job.id == parent.id
    expected = [child.id for child in repository.children(parent.id, workspace_id=workspace.workspace_id)]
    assert [child.id for child in children] == expected
    assert len([item for item in statements if item.lstrip().upper().startswith("SELECT")]) == 1
    other_workspace = SqlControlPlaneRepository(mysql_sessions).create_workspace(
        owner_scope_id=f"other-{new_ulid()}", title="Other")
    assert repository.get_with_children(parent.id, workspace_id=other_workspace) == (None, [])
    assert repository.get_with_children("missing", workspace_id=workspace.workspace_id) == (None, [])
