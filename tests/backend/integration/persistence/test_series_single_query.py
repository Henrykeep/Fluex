"""系列列表/单系列读取把系列行与视频卡合并为单条 SELECT。"""

import json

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


def _seed_linked_series(mysql_sessions, *, workspace_id: str) -> tuple[str, str]:
    series_id = new_ulid()
    video_id = new_ulid()
    payload = {"is_agent_managed": True, "videos": [
        {"source_id": "BV1linked", "title": "Linked One", "source_url": "https://b23.tv/x",
         "duration_seconds": 120, "provider": "bilibili"},
    ]}
    with mysql_sessions.begin() as session:
        session.execute(text("""INSERT INTO series (id,workspace_id,title,position,source_kind,storage_mode,external_source_url,import_published,row_version)
            VALUES (:id,:workspace,'Linked Series',1,'linked','copy','https://space.bilibili.com/1',1,1)"""),
            {"id": series_id, "workspace": workspace_id})
        session.execute(text("INSERT INTO linked_series_metadata (series_id,payload) VALUES (:series,:payload)"),
            {"series": series_id, "payload": json.dumps(payload)})
        session.execute(text("""INSERT INTO videos (id,series_id,title,source_kind,external_source_id,content_version,row_version)
            VALUES (:video,:series,'Linked One','bilibili','BV1linked',0,1)"""),
            {"video": video_id, "series": series_id})
    return series_id, video_id


def test_list_series_reads_series_and_videos_in_one_query(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    control = SqlControlPlaneRepository(mysql_sessions)
    second_video_id = control.create_video(series_id=series_id, title="Second", source_kind="local")
    empty_series_id = control.create_series(workspace_id=workspace.workspace_id, title="Empty", position=2)
    linked_series_id, linked_video_id = _seed_linked_series(mysql_sessions, workspace_id=workspace.workspace_id)

    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        series_list = workspace.list_series()
    finally:
        stop()

    assert len(_selects(statements)) == 1
    assert [item.id for item in series_list] == [series_id, linked_series_id, empty_series_id]
    by_id = {item.id: item for item in series_list}
    assert {card.id for card in by_id[series_id].videos} == {video_id, second_video_id}
    assert by_id[series_id].is_linked is False
    assert by_id[empty_series_id].videos == []
    linked = by_id[linked_series_id]
    assert (linked.is_linked, linked.is_agent_managed, linked.kind) == (True, True, "standard")
    card = linked.videos[0]
    assert (card.id, card.is_linked, card.provider, card.source_id) == (linked_video_id, True, "bilibili", "BV1linked")
    assert card.duration_seconds == 120.0


def test_get_series_reads_series_and_videos_in_one_query(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        series = workspace.get_series(series_id)
    finally:
        stop()

    assert len(_selects(statements)) == 1
    assert series is not None
    assert series.id == series_id
    assert [card.id for card in series.videos] == [video_id]


def test_get_series_reads_a_series_without_videos(stored_video, mysql_sessions):
    workspace, _series_id, _video_id = stored_video
    empty_series_id = SqlControlPlaneRepository(mysql_sessions).create_series(
        workspace_id=workspace.workspace_id, title="Empty", position=3)

    series = workspace.get_series(empty_series_id)

    assert series is not None
    assert (series.title, series.videos) == ("Empty", [])


def test_get_series_missing_uses_one_query_and_returns_none(stored_video, mysql_sessions):
    workspace, _series_id, _video_id = stored_video
    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        series = workspace.get_series(new_ulid())
    finally:
        stop()

    assert series is None
    assert len(_selects(statements)) == 1
