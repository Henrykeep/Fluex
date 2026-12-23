"""系列/库卡片加载把封面产物并入视频查询，不再单独扫描封面。"""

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


def _seed_cover_fixtures(mysql_sessions, *, workspace_id: str, video_id: str, second_video_id: str) -> None:
    _seed_artifact(mysql_sessions, workspace_id=workspace_id, video_id=video_id,
                   kind="cover", blob_key=f"artifacts/{video_id}/cover-old.jpg", sha256="1" * 40,
                   created_at=datetime(2024, 1, 1, 12, 0, 0))
    _seed_artifact(mysql_sessions, workspace_id=workspace_id, video_id=video_id,
                   kind="cover", blob_key=f"artifacts/{video_id}/cover-new.jpg", sha256="2" * 40,
                   created_at=datetime(2024, 1, 2, 12, 0, 0))
    _seed_artifact(mysql_sessions, workspace_id=workspace_id, video_id=video_id,
                   kind="screenshot", blob_key=f"artifacts/{video_id}/chapter-01.jpg", sha256="3" * 40,
                   created_at=datetime(2024, 1, 3, 12, 0, 0))
    _seed_artifact(mysql_sessions, workspace_id=workspace_id, video_id=second_video_id,
                   kind="screenshot", blob_key=f"artifacts/{second_video_id}/chapter-01.jpg", sha256="4" * 40,
                   created_at=datetime(2024, 1, 4, 12, 0, 0))


def test_list_series_reads_covers_in_the_video_query(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    second_video_id = SqlControlPlaneRepository(mysql_sessions).create_video(
        series_id=series_id, title="Second", source_kind="local")
    _seed_cover_fixtures(mysql_sessions, workspace_id=workspace.workspace_id,
                         video_id=video_id, second_video_id=second_video_id)

    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        series_list = workspace.list_series()
    finally:
        stop()

    selects = _selects(statements)
    assert len(selects) == 2
    assert selects[1].count("FROM artifacts") == 2
    cards = {card.id: card for item in series_list for card in item.videos}
    assert cards[video_id].cover_url.endswith("v=" + "2" * 12)
    assert cards[second_video_id].cover_url.endswith("v=" + "4" * 12)


def test_get_series_reads_covers_in_the_video_query(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    second_video_id = SqlControlPlaneRepository(mysql_sessions).create_video(
        series_id=series_id, title="Second", source_kind="local")
    _seed_cover_fixtures(mysql_sessions, workspace_id=workspace.workspace_id,
                         video_id=video_id, second_video_id=second_video_id)

    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        series = workspace.get_series(series_id)
    finally:
        stop()

    selects = _selects(statements)
    assert len(selects) == 2
    assert selects[1].count("FROM artifacts") == 2
    cards = {card.id: card for card in series.videos}
    assert cards[video_id].cover_url.endswith("v=" + "2" * 12)
    assert cards[second_video_id].cover_url.endswith("v=" + "4" * 12)


def test_series_cards_without_artifacts_have_no_cover(stored_video):
    workspace, series_id, video_id = stored_video

    series = workspace.get_series(series_id)

    assert [card.cover_url for card in series.videos] == [""]
