"""幂等提交校验复用加锁读取的数据库时钟，不再单独读取 now()。"""

from datetime import timedelta

from sqlalchemy import event, func, select

from backend.core.ids import new_ulid
from backend.video_summary.infrastructure.persistence.control_plane_repository import SqlControlPlaneRepository
from backend.video_summary.infrastructure.persistence.models import IdempotencyKey


def _record(engine):
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    return statements, lambda: event.remove(engine, "before_cursor_execute", record)


def test_repeated_submit_reads_clock_with_idempotency_lock(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    repository = SqlControlPlaneRepository(mysql_sessions)
    scope_id = f"idempotent-clock-{new_ulid()}"
    submitted = repository.submit_job(
        workspace_id=workspace.workspace_id, resource_type="video", resource_id=video_id,
        operation="generate_summary", request_payload={"series_id": series_id}, active_key=None,
        idempotency_scope_id=scope_id, idempotency_key="repeat",
    )
    assert submitted.created is True

    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        repeated = repository.submit_job(
            workspace_id=workspace.workspace_id, resource_type="video", resource_id=video_id,
            operation="generate_summary", request_payload={"series_id": series_id}, active_key=None,
            idempotency_scope_id=scope_id, idempotency_key="repeat",
        )
    finally:
        stop()

    selects = [item for item in statements if item.lstrip().upper().startswith("SELECT")]
    assert any(
        "now()" in item.lower() and "for update" in item.lower() and "idempotency_keys" in item.lower()
        for item in selects
    )
    assert not any(item.strip().lower().startswith("select now()") for item in selects)
    assert repeated.id == submitted.id and repeated.created is False


def test_expired_idempotency_record_is_replaced(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    repository = SqlControlPlaneRepository(mysql_sessions)
    scope_id = f"idempotent-expired-{new_ulid()}"
    first = repository.submit_job(
        workspace_id=workspace.workspace_id, resource_type="video", resource_id=video_id,
        operation="generate_summary", request_payload={"series_id": series_id}, active_key=None,
        idempotency_scope_id=scope_id, idempotency_key="expired",
    )
    assert first.created is True
    with mysql_sessions.begin() as session:
        record = session.scalar(
            select(IdempotencyKey).where(IdempotencyKey.scope_id == scope_id, IdempotencyKey.key == "expired")
        )
        record.expires_at = session.scalar(select(func.now())) - timedelta(seconds=1)

    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        second = repository.submit_job(
            workspace_id=workspace.workspace_id, resource_type="video", resource_id=video_id,
            operation="generate_summary", request_payload={"series_id": series_id}, active_key=None,
            idempotency_scope_id=scope_id, idempotency_key="expired",
        )
    finally:
        stop()

    selects = [item for item in statements if item.lstrip().upper().startswith("SELECT")]
    assert any(
        "now()" in item.lower() and "for update" in item.lower() and "idempotency_keys" in item.lower()
        for item in selects
    )
    assert not any(item.strip().lower().startswith("select now()") for item in selects)
    assert second.created is True and second.id != first.id
    with mysql_sessions() as session:
        record = session.scalar(
            select(IdempotencyKey).where(IdempotencyKey.scope_id == scope_id, IdempotencyKey.key == "expired")
        )
        assert record is not None and record.job_id == second.id
