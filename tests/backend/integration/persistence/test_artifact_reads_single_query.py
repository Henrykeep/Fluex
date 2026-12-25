"""视频附属制品（知识卡/笔记/截图证据）读取把归属预检并入单条查询，语义保持不变。"""

import json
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


def _seed_card(mysql_sessions, *, video_id: str, ordinal: int, title: str, related=None) -> str:
    card_id = new_ulid()
    with mysql_sessions.begin() as session:
        session.execute(text("""INSERT INTO knowledge_cards (id,video_id,ordinal,title,kind,summary,details,tags,keywords,related_card_ids)
            VALUES (:id,:video,:ordinal,:title,'concept',:summary,:details,CAST(:tags AS JSON),CAST(:keywords AS JSON),CAST(:related AS JSON))"""),
            {"id": card_id, "video": video_id, "ordinal": ordinal, "title": title,
             "summary": f"{title} summary", "details": f"{title} details",
             "tags": json.dumps([f"{title.lower()}-tag"]), "keywords": json.dumps([f"{title.lower()}-keyword"]),
             "related": json.dumps(related or [])})
    return card_id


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


def _seed_evidence(mysql_sessions, *, video_id: str, ordinal: int, timestamp_ms: int, value: str) -> None:
    with mysql_sessions.begin() as session:
        session.execute(text("INSERT INTO ai_summary_visual_evidence (id,video_id,ordinal,timestamp_ms,text) VALUES (:id,:video,:ordinal,:timestamp,:text)"),
            {"id": new_ulid(), "video": video_id, "ordinal": ordinal, "timestamp": timestamp_ms, "text": value})


def test_knowledge_cards_read_is_one_query(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    first_id = _seed_card(mysql_sessions, video_id=video_id, ordinal=0, title="First")
    second_id = _seed_card(mysql_sessions, video_id=video_id, ordinal=1, title="Second", related=[first_id])

    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        result = workspace.get_video_knowledge_cards(series_id, video_id)
    finally:
        stop()

    selects = _selects(statements)
    assert len(selects) == 1
    assert "knowledge_cards" in selects[0]
    assert result is not None
    assert result.title == "Video"
    assert [card.id for card in result.cards] == [first_id, second_id]
    assert [card.title for card in result.cards] == ["First", "Second"]
    assert result.cards[0].tags == ["first-tag"]
    assert result.cards[0].keywords == ["first-keyword"]
    assert result.cards[1].related_card_ids == [first_id]


def test_knowledge_cards_read_without_cards_returns_empty_list(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video

    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        result = workspace.get_video_knowledge_cards(series_id, video_id)
    finally:
        stop()

    assert len(_selects(statements)) == 1
    assert result is not None
    assert result.title == "Video"
    assert result.cards == []


def test_notes_read_is_one_query_and_keeps_filters(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    later_id = _seed_note(mysql_sessions, video_id=video_id, title="Later",
                          updated_at=datetime(2024, 1, 2, 12, 0, 0))
    earlier_id = _seed_note(mysql_sessions, video_id=video_id, title="Earlier",
                            updated_at=datetime(2024, 1, 1, 12, 0, 0))
    _seed_note(mysql_sessions, video_id=video_id, title="Agent", source="agent")
    _seed_note(mysql_sessions, video_id=video_id, title="Deleted",
               deleted_at=datetime(2024, 1, 3, 12, 0, 0))

    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        result = workspace.get_video_notes(series_id, video_id)
    finally:
        stop()

    selects = _selects(statements)
    assert len(selects) == 1
    assert "notes" in selects[0]
    assert result is not None
    assert result.title == "Video"
    assert [note.id for note in result.notes] == [later_id, earlier_id]
    assert [note.title for note in result.notes] == ["Later", "Earlier"]


def test_notes_read_without_notes_returns_empty_list(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video

    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        result = workspace.get_video_notes(series_id, video_id)
    finally:
        stop()

    assert len(_selects(statements)) == 1
    assert result is not None
    assert result.notes == []


def test_visual_evidence_read_is_one_query(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    _seed_evidence(mysql_sessions, video_id=video_id, ordinal=0, timestamp_ms=500, value="first frame")
    _seed_evidence(mysql_sessions, video_id=video_id, ordinal=1, timestamp_ms=2500, value="second frame")

    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        result = workspace.get_video_ai_summary_visual_evidence(series_id, video_id)
    finally:
        stop()

    selects = _selects(statements)
    assert len(selects) == 1
    assert "ai_summary_visual_evidence" in selects[0]
    assert result is not None
    assert [(frame.timestamp_seconds, frame.text) for frame in result.frames] == [(0.5, "first frame"), (2.5, "second frame")]


def test_visual_evidence_read_without_frames_returns_empty_list(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video

    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        result = workspace.get_video_ai_summary_visual_evidence(series_id, video_id)
    finally:
        stop()

    assert len(_selects(statements)) == 1
    assert result is not None
    assert result.frames == []


def test_artifact_reads_return_none_for_a_missing_video(stored_video):
    workspace, series_id, _ = stored_video

    assert workspace.get_video_knowledge_cards(series_id, "missing-video") is None
    assert workspace.get_video_notes(series_id, "missing-video") is None
    assert workspace.get_video_ai_summary_visual_evidence(series_id, "missing-video") is None


def test_artifact_reads_keep_each_reads_soft_delete_predicate(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    _seed_card(mysql_sessions, video_id=video_id, ordinal=0, title="First")
    _seed_note(mysql_sessions, video_id=video_id, title="Note")
    _seed_evidence(mysql_sessions, video_id=video_id, ordinal=0, timestamp_ms=500, value="frame")

    # 知识卡与笔记的历史预检不看系列软删，截图证据的历史预检（get_video_title）会看：并入查询后各自保持一致。
    with mysql_sessions.begin() as session:
        session.execute(text("UPDATE series SET deleted_at=NOW() WHERE id=:series"), {"series": series_id})
    assert workspace.get_video_knowledge_cards(series_id, video_id) is not None
    assert workspace.get_video_notes(series_id, video_id) is not None
    assert workspace.get_video_ai_summary_visual_evidence(series_id, video_id) is None

    with mysql_sessions.begin() as session:
        session.execute(text("UPDATE videos SET deleted_at=NOW() WHERE id=:video"), {"video": video_id})
    assert workspace.get_video_knowledge_cards(series_id, video_id) is None
    assert workspace.get_video_notes(series_id, video_id) is None
    assert workspace.get_video_ai_summary_visual_evidence(series_id, video_id) is None
