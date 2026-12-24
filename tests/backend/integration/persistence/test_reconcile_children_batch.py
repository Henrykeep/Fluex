"""系列批次收尾：一次 IN 加锁取回全部待收尾父任务的子任务。"""

from sqlalchemy import event

from backend.core.ids import new_ulid
from backend.video_summary.infrastructure.persistence.job_repository import SqlJobRepository
from backend.video_summary.infrastructure.persistence.models import Job


def _record(engine):
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    return statements, lambda: event.remove(engine, "before_cursor_execute", record)


def _child_selects(statements):
    selects = [item for item in statements if item.lstrip().upper().startswith("SELECT")]
    return [item for item in selects if "parent_job_id IN" in " ".join(item.split())]


def _add_batch(session, *, workspace_id, series_id, video_id, outcomes):
    parent_id = new_ulid()
    session.add(Job(id=parent_id, workspace_id=workspace_id, resource_type="series",
        resource_id=series_id, operation="generate_series_batch", status="waiting_children",
        request_payload={}))
    for index, outcome in enumerate(outcomes):
        session.add(Job(id=new_ulid(), workspace_id=workspace_id, parent_job_id=parent_id,
            resource_type="video", resource_id=f"{video_id}-{index}", operation="generate_summary",
            status=outcome, request_payload={}))
    return parent_id


def test_reconcile_locks_all_children_in_one_select(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    repository = SqlJobRepository(mysql_sessions)
    # 先清掉此前测试可能遗留的可收尾批次，保证语句计数只反映本次两个批次。
    repository.reconcile_series_batches()
    with mysql_sessions.begin() as session:
        succeeded_id = _add_batch(session, workspace_id=workspace.workspace_id,
            series_id=series_id, video_id=video_id, outcomes=["succeeded", "succeeded"])
        failed_id = _add_batch(session, workspace_id=workspace.workspace_id,
            series_id=series_id, video_id=video_id, outcomes=["succeeded", "failed"])

    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        finalized = repository.reconcile_series_batches()
    finally:
        stop()

    # 两个父任务的子任务合并为一次带 FOR UPDATE 的 IN 查询。
    assert len(_child_selects(statements)) == 1
    assert {succeeded_id, failed_id} <= {job_id for job_id, _ in finalized}
    assert repository.get(succeeded_id, workspace_id=workspace.workspace_id).status == "succeeded"
    failed = repository.get(failed_id, workspace_id=workspace.workspace_id)
    assert failed.status == "failed"
    assert failed.failure_code == "child_generation_failed"
