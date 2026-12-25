"""资源最新任务查询必须走资源索引，而不是逆序扫描整个工作区的任务历史。"""

from datetime import datetime, timedelta, timezone
import json

from sqlalchemy import text

from backend.core.ids import new_ulid

_RESOURCES = 200
_JOBS_PER_RESOURCE = 5


def _seed_jobs(session, *, workspace_id: str, target: str) -> None:
    """目标资源的历史任务排在最前（最旧），旧计划必须穿透其余全部任务才能命中。"""
    base = datetime(2026, 1, 1, tzinfo=timezone.utc)
    rows = []
    sequence = 0
    resources = [target] + [f"video-{index:04d}" for index in range(1, _RESOURCES)]
    for resource in resources:
        for _ in range(_JOBS_PER_RESOURCE):
            created = base + timedelta(seconds=sequence)
            sequence += 1
            rows.append({
                "id": new_ulid(),
                "workspace": workspace_id,
                "resource": resource,
                "created": created,
                "updated": created,
                "available": created,
                "payload": json.dumps({}),
            })
    session.execute(text("""INSERT INTO jobs (id,workspace_id,resource_type,resource_id,operation,status,
        request_payload,attempt_count,max_attempts,available_at,accounting_status,created_at,updated_at)
        VALUES (:id,:workspace,'video',:resource,'generate_summary','succeeded',
        :payload,1,3,:available,'none',:created,:updated)"""), rows)


def _explain(session, *, workspace_id: str, resource_id: str) -> dict:
    rows = session.execute(text("""EXPLAIN
        SELECT id FROM jobs
        WHERE workspace_id=:workspace AND resource_id=:resource
        AND operation IN ('generate_summary')
        ORDER BY created_at DESC LIMIT 1"""),
        {"workspace": workspace_id, "resource": resource_id}).mappings().all()
    return rows[0]


def test_latest_for_resource_uses_resource_index(stored_video, mysql_sessions):
    """与 latest_for_resource(_with_events) 相同的过滤/排序形状必须命中资源索引。"""
    workspace, _series_id, _video_id = stored_video
    target = "video-0000"
    with mysql_sessions.begin() as session:
        _seed_jobs(session, workspace_id=workspace.workspace_id, target=target)

    with mysql_sessions() as session:
        plan = _explain(session, workspace_id=workspace.workspace_id, resource_id=target)

    # 命中 (workspace_id, resource_id, operation, created_at) 前缀后，行数估计只覆盖目标资源。
    assert plan["key"] == "ix_jobs_resource_created"
    assert plan["rows"] <= _JOBS_PER_RESOURCE
