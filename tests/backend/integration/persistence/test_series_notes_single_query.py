"""系列手写笔记读取把存在性预检并入单条查询。"""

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


def _seed_note(mysql_sessions, *, video_id: str, title: str, source: str = "manual",
               deleted_at=None, updated_at: datetime | None = None) -> str:
    note_id = new_ulid()
    updated_at = updated_at or datetime(2024, 1, 1, 12, 0, 0)
    with mysql_sessions.begin() as session:
        session.execute(text("""INSERT INTO notes (id,video_id,title,content,source,row_version,deleted_at,created_at,updated_at)
            VALUES (:id,:video,:title,:content,:source,1,:deleted,:updated,:updated)"""),
            {"id": note_id, "video": video_id, "title": title, "content": f"{title} content",
             "source": source, "deleted": deleted_at, "updated": updated_at})
    return note_id


def test_series_notes_read_is_one_query_and_groups_by_video(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    control = SqlControlPlaneRepository(mysql_sessions)
    second_video_id = control.create_video(series_id=series_id, title="Second video", source_kind="local")
    control.create_video(series_id=series_id, title="No notes", source_kind="local")

    earlier_note = _seed_note(mysql_sessions, video_id=video_id, title="Earlier",
                              updated_at=datetime(2024, 1, 1, 12, 0, 0))
    later_note = _seed_note(mysql_sessions, video_id=video_id, title="Later",
                            updated_at=datetime(2024, 1, 5, 12, 0, 0))
    _seed_note(mysql_sessions, video_id=video_id, title="Agent", source="agent")
    _seed_note(mysql_sessions, video_id=video_id, title="Deleted", deleted_at=datetime(2024, 1, 2, 12, 0, 0))
    second_note = _seed_note(mysql_sessions, video_id=second_video_id, title="Second")

    # 固定两条视频的创建时间，避免同秒创建时排序不稳定。
    with mysql_sessions.begin() as session:
        session.execute(text("UPDATE videos SET created_at=:created WHERE id=:video"), {"created": datetime(2024, 1, 2), "video": video_id})
        session.execute(text("UPDATE videos SET created_at=:created WHERE id=:video"), {"created": datetime(2024, 1, 1), "video": second_video_id})

    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        result = workspace.get_series_notes(series_id)
    finally:
        stop()

    selects = _selects(statements)
    assert len(selects) == 1
    assert result is not None
    assert [entry.video_id for entry in result] == [second_video_id, video_id]
    assert [entry.title for entry in result] == ["Second video", "Video"]
    assert [note.id for note in result[0].notes] == [second_note]
    assert [note.id for note in result[1].notes] == [later_note, earlier_note]
    assert [note.title for note in result[1].notes] == ["Later", "Earlier"]


def test_series_notes_read_without_notes_returns_empty_list(stored_video, mysql_sessions):
    workspace, series_id, _ = stored_video

    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        result = workspace.get_series_notes(series_id)
    finally:
        stop()

    assert len(_selects(statements)) == 1
    assert result == []


def test_series_notes_read_returns_none_for_missing_or_deleted_series(stored_video, mysql_sessions):
    workspace, series_id, _ = stored_video

    assert workspace.get_series_notes("missing-series") is None

    with mysql_sessions.begin() as session:
        session.execute(text("UPDATE series SET deleted_at=NOW() WHERE id=:series"), {"series": series_id})
    assert workspace.get_series_notes(series_id) is None
