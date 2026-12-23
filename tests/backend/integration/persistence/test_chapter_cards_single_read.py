"""章节卡片读取只查总结行，不再加载全文转写。"""

import json

from sqlalchemy import event, text

from backend.core.ids import new_ulid

_PAYLOAD = {
    "chapters": [
        {
            "id": "chapter-a",
            "title": "Chapter A",
            "summary": "Body A",
            "start_seconds": 0,
            "end_seconds": 5,
            "kind": "chapter",
            "key_points": ["first", "second"],
            "image_filename": "chapter-01.jpg",
        }
    ]
}


def _seed_summary(mysql_sessions, *, video_id: str) -> None:
    with mysql_sessions.begin() as session:
        session.execute(text("""INSERT INTO summaries (video_id,content_version,title,markdown,payload,content_format_version)
            VALUES (:video,1,:title,'# Summary',:payload,1)"""),
            {"video": video_id, "title": "Summary Title", "payload": json.dumps(_PAYLOAD)})
        session.execute(text("""INSERT INTO transcript_segments (id,video_id,content_version,ordinal,start_ms,end_ms,text)
            VALUES (:id,:video,1,0,0,2000,'first words')"""),
            {"id": new_ulid(), "video": video_id})


def _record(engine):
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    return statements, lambda: event.remove(engine, "before_cursor_execute", record)


def test_chapter_cards_read_skips_transcript(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    _seed_summary(mysql_sessions, video_id=video_id)
    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        cards = workspace.get_video_chapter_cards(series_id, video_id)
    finally:
        stop()

    selects = [item for item in statements if item.lstrip().upper().startswith("SELECT")]
    assert len(selects) == 1
    assert "transcript_segments" not in selects[0]
    assert cards.title == "Summary Title"
    assert len(cards.cards) == 1
    card = cards.cards[0]
    assert (card.id, card.title, card.summary) == ("chapter-a", "Chapter A", "Body A")
    assert card.key_points == ["first", "second"]
    assert (card.start_seconds, card.end_seconds, card.kind) == (0.0, 5.0, "chapter")


def test_chapter_cards_missing_summary_returns_none(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    assert workspace.get_video_chapter_cards(series_id, video_id) is None


def test_video_summary_still_attaches_transcript_to_chapters(stored_video, mysql_sessions):
    """共享 `_summary_row` 后，完整总结仍按原语义为章节附加转写与截图地址。"""
    workspace, series_id, video_id = stored_video
    _seed_summary(mysql_sessions, video_id=video_id)
    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        summary = workspace.get_video_summary(series_id, video_id)
    finally:
        stop()

    selects = [item for item in statements if item.lstrip().upper().startswith("SELECT")]
    assert len(selects) == 2
    assert any("transcript_segments" in item for item in selects)
    chapter = summary.summary["chapters"][0]
    assert chapter["transcript_segments"] == [{"start_seconds": 0.0, "end_seconds": 2.0, "text": "first words"}]
    assert chapter["image_url"].endswith("/screenshots/chapter-01.jpg")
