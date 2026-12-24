"""课件 PDF 导出：一次查询物化全部幻灯片制品，而非逐文件查询。"""

import hashlib
from datetime import datetime

from sqlalchemy import event, text

from backend.core.ids import new_ulid


def _record(engine):
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    return statements, lambda: event.remove(engine, "before_cursor_execute", record)


def _selects(statements):
    return [item for item in statements if item.lstrip().upper().startswith("SELECT")]


def _seed_artifact(mysql_sessions, *, workspace_id: str, video_id: str, blob_key: str,
                   payload: bytes, created_at: datetime) -> None:
    with mysql_sessions.begin() as session:
        session.execute(text("""INSERT INTO artifacts (id,workspace_id,video_id,content_version,kind,blob_key,sha256,byte_size,media_type,created_at,updated_at)
            VALUES (:id,:workspace,:video,1,'courseware_slide',:key,:sha,:size,'image/webp',:created,:created)"""),
            {"id": new_ulid(), "workspace": workspace_id, "video": video_id, "key": blob_key,
             "sha": hashlib.sha256(payload).hexdigest(), "size": len(payload), "created": created_at})


def _write_blob(tmp_path, blob_key: str, payload: bytes) -> None:
    path = tmp_path / "blobs" / "objects" / blob_key
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)


def test_materialize_artifacts_reads_all_slides_in_one_select(stored_video, mysql_sessions, tmp_path):
    workspace, _series_id, video_id = stored_video
    old_payload, new_payload, other_payload = b"old slide", b"new slide", b"second slide"
    fixtures = [
        (f"artifacts/{video_id}/courseware_slide/old/slide-01.webp", old_payload, datetime(2024, 1, 1, 12, 0, 0)),
        (f"artifacts/{video_id}/courseware_slide/new/slide-01.webp", new_payload, datetime(2024, 1, 2, 12, 0, 0)),
        (f"artifacts/{video_id}/courseware_slide/second/slide-02.webp", other_payload, datetime(2024, 1, 3, 12, 0, 0)),
    ]
    for blob_key, payload, created_at in fixtures:
        _seed_artifact(mysql_sessions, workspace_id=workspace.workspace_id, video_id=video_id,
            blob_key=blob_key, payload=payload, created_at=created_at)
        _write_blob(tmp_path, blob_key, payload)

    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        resolved = workspace.materialize_artifacts(
            video_id=video_id, kind="courseware_slide",
            filenames=["slide-01.webp", "slide-02.webp", "missing.webp", "../evil.webp", "slide-02.webp"])
    finally:
        stop()

    # 全部幻灯片元数据一次 SELECT。
    assert len(_selects(statements)) == 1
    # 同名多版本取最新创建的；重复请求去重；非法文件名不落库查询。
    assert resolved["slide-01.webp"].read_bytes() == new_payload
    assert resolved["slide-02.webp"].read_bytes() == other_payload
    assert resolved["missing.webp"] is None
    assert "../evil.webp" not in resolved
    # 与逐文件读取口径一致。
    single = workspace.materialize_artifact(
        video_id=video_id, kind="courseware_slide", filename="slide-01.webp")
    assert single == resolved["slide-01.webp"]


def test_materialize_artifacts_empty_selection_runs_no_query(stored_video, mysql_sessions):
    workspace, _series_id, video_id = stored_video

    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        resolved = workspace.materialize_artifacts(
            video_id=video_id, kind="courseware_slide", filenames=[])
    finally:
        stop()

    assert resolved == {}
    assert _selects(statements) == []


def test_materialize_artifacts_treats_unverifiable_blobs_as_missing(stored_video, mysql_sessions, tmp_path):
    workspace, _series_id, video_id = stored_video
    blob_key = f"artifacts/{video_id}/courseware_slide/broken/slide-01.webp"
    _seed_artifact(mysql_sessions, workspace_id=workspace.workspace_id, video_id=video_id,
        blob_key=blob_key, payload=b"expected bytes", created_at=datetime(2024, 1, 1, 12, 0, 0))
    # 落盘内容与记录的 sha256 不一致：blob 校验失败按缺失处理。
    _write_blob(tmp_path, blob_key, b"tampered bytes")

    resolved = workspace.materialize_artifacts(
        video_id=video_id, kind="courseware_slide", filenames=["slide-01.webp"])

    assert resolved == {"slide-01.webp": None}
