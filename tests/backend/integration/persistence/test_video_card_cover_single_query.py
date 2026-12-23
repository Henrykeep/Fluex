"""视频卡片封面读取把产物查询并入主查询，封面优先级语义保持不变。"""

from datetime import datetime

from sqlalchemy import event, text

from backend.core.ids import new_ulid
from backend.video_summary.infrastructure.persistence.control_plane_repository import SqlControlPlaneRepository


def _record(engine):
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    return statements, lambda: event.remove(engine, "before_cursor_execute", record)


def _selects(statements):
    return [item for item in statements if item.lstrip().upper().startswith("SELECT")]


def _seed_artifact(mysql_sessions, *, workspace_id: str, video_id: str, kind: str,
                   blob_key: str, sha256: str, created_at: datetime) -> None:
    with mysql_sessions.begin() as session:
        session.execute(text("""INSERT INTO artifacts (id,workspace_id,video_id,content_version,kind,blob_key,sha256,byte_size,media_type,created_at,updated_at)
            VALUES (:id,:workspace,:video,1,:kind,:key,:sha,10,'image/jpeg',:created,:created)"""),
            {"id": new_ulid(), "workspace": workspace_id, "video": video_id, "kind": kind,
             "key": blob_key, "sha": sha256, "created": created_at})


def test_video_card_reads_cover_in_one_query_and_prefers_the_latest_cover(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    _seed_artifact(mysql_sessions, workspace_id=workspace.workspace_id, video_id=video_id,
                   kind="cover", blob_key=f"artifacts/{video_id}/cover.jpg", sha256="1" * 40,
                   created_at=datetime(2024, 1, 1, 12, 0, 0))
    _seed_artifact(mysql_sessions, workspace_id=workspace.workspace_id, video_id=video_id,
                   kind="cover", blob_key=f"artifacts/{video_id}/cover-2.jpg", sha256="2" * 40,
                   created_at=datetime(2024, 1, 2, 12, 0, 0))
    _seed_artifact(mysql_sessions, workspace_id=workspace.workspace_id, video_id=video_id,
                   kind="screenshot", blob_key=f"artifacts/{video_id}/chapter-01.jpg", sha256="3" * 40,
                   created_at=datetime(2024, 1, 3, 12, 0, 0))

    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        card = workspace.get_video_card(series_id, video_id)
    finally:
        stop()

    selects = _selects(statements)
    assert len(selects) == 1
    assert "artifacts" in selects[0]
    assert card is not None
    assert card.cover_url.endswith("v=" + "2" * 12)


def test_video_card_falls_back_to_the_first_chapter_screenshot(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    other_video_id = SqlControlPlaneRepository(mysql_sessions).create_video(
        series_id=series_id, title="Other", source_kind="local")
    _seed_artifact(mysql_sessions, workspace_id=workspace.workspace_id, video_id=other_video_id,
                   kind="screenshot", blob_key=f"artifacts/{other_video_id}/chapter-01.jpg", sha256="4" * 40,
                   created_at=datetime(2024, 1, 2, 12, 0, 0))

    card = workspace.get_video_card(series_id, other_video_id)

    assert card is not None
    assert card.cover_url.endswith("v=" + "4" * 12)


def test_video_card_without_artifacts_has_no_cover(stored_video):
    workspace, series_id, video_id = stored_video

    card = workspace.get_video_card(series_id, video_id)

    assert card is not None
    assert card.cover_url == ""
