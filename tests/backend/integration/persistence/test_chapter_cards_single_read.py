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


def _record_rows(engine):
    captures = []

    def record(conn, cursor, statement, parameters, context, executemany):
        captures.append((statement, cursor.rowcount))

    event.listen(engine, "after_cursor_execute", record)
    return captures, lambda: event.remove(engine, "after_cursor_execute", record)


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
    """完整总结把总结行与转写分片合并为一条 SELECT，章节转写与截图地址语义不变。"""
    workspace, series_id, video_id = stored_video
    _seed_summary(mysql_sessions, video_id=video_id)
    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        summary = workspace.get_video_summary(series_id, video_id)
    finally:
        stop()

    selects = [item for item in statements if item.lstrip().upper().startswith("SELECT")]
    assert len(selects) == 1
    assert "transcript_segments" in selects[0]
    chapter = summary.summary["chapters"][0]
    assert chapter["transcript_segments"] == [{"start_seconds": 0.0, "end_seconds": 2.0, "text": "first words"}]
    assert chapter["image_url"].endswith("/screenshots/chapter-01.jpg")


def test_video_summary_without_transcript_segments_keeps_an_empty_chapter_list(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    with mysql_sessions.begin() as session:
        session.execute(text("""INSERT INTO summaries (video_id,content_version,title,markdown,payload,content_format_version)
            VALUES (:video,1,'Summary Title','# Summary',:payload,1)"""),
            {"video": video_id, "payload": json.dumps(_PAYLOAD)})

    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        summary = workspace.get_video_summary(series_id, video_id)
    finally:
        stop()

    selects = [item for item in statements if item.lstrip().upper().startswith("SELECT")]
    assert len(selects) == 1
    assert summary is not None
    assert summary.summary["chapters"][0]["transcript_segments"] == []


def test_video_summary_missing_returns_none_in_one_query(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        assert workspace.get_video_summary(series_id, video_id) is None
    finally:
        stop()

    selects = [item for item in statements if item.lstrip().upper().startswith("SELECT")]
    assert len(selects) == 1


def test_video_summary_without_summary_row_does_not_transfer_segments(stored_video, mysql_sessions):
    """总结尚未生成时即使已有分片也直接返回 None，不把分片行读出来。"""
    workspace, series_id, video_id = stored_video
    with mysql_sessions.begin() as session:
        session.execute(text("""INSERT INTO transcript_segments (id,video_id,content_version,ordinal,start_ms,end_ms,text)
            VALUES (:id,:video,1,:ordinal,:start,:end,:text)"""),
            [{"id": new_ulid(), "video": video_id, "ordinal": ordinal,
              "start": ordinal * 1000, "end": (ordinal + 1) * 1000, "text": f"segment {ordinal}"}
             for ordinal in range(3)])

    captures, stop = _record_rows(mysql_sessions.kw["bind"])
    try:
        assert workspace.get_video_summary(series_id, video_id) is None
    finally:
        stop()

    selects = [(statement, rowcount) for statement, rowcount in captures if statement.lstrip().upper().startswith("SELECT")]
    assert len(selects) == 1
    statement, rowcount = selects[0]
    # 分片分支被"总结存在"条件抑制：结果集为空，没有分片被读回。
    assert rowcount == 0
    segment_branch = statement.split("UNION ALL", 1)[1]
    assert "summaries" in segment_branch


def test_video_summary_large_transcript_never_repeats_the_payload_per_segment(stored_video, mysql_sessions):
    """长转写（1000 段）下 payload 只随总结行返回一次，不会按分片逐行复制。"""
    workspace, series_id, video_id = stored_video
    payload = {
        "chapters": [
            {
                "id": "chapter-a",
                "title": "Chapter A",
                "summary": "长" * 10_000,
                "start_seconds": 0,
                "end_seconds": 2000,
                "image_filename": "chapter-01.jpg",
            }
        ]
    }
    with mysql_sessions.begin() as session:
        session.execute(text("""INSERT INTO summaries (video_id,content_version,title,markdown,payload,content_format_version)
            VALUES (:video,1,'Summary Title','# Summary',:payload,1)"""),
            {"video": video_id, "payload": json.dumps(payload)})
        session.execute(text("""INSERT INTO transcript_segments (id,video_id,content_version,ordinal,start_ms,end_ms,text)
            VALUES (:id,:video,1,:ordinal,:start,:end,:text)"""),
            [{"id": new_ulid(), "video": video_id, "ordinal": ordinal,
              "start": ordinal * 2000, "end": (ordinal + 1) * 2000, "text": f"segment {ordinal}"}
             for ordinal in range(1000)])

    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        summary = workspace.get_video_summary(series_id, video_id)
    finally:
        stop()

    selects = [item for item in statements if item.lstrip().upper().startswith("SELECT")]
    assert len(selects) == 1
    summary_branch, segment_branch = selects[0].split("UNION ALL", 1)
    assert "su.payload" in summary_branch
    # 分片分支只取时间与文本：payload 不会随 1000 条分片重复物化。
    assert "su.payload" not in segment_branch
    assert "g.start_ms" in segment_branch and "g.text" in segment_branch
    segments = summary.summary["chapters"][0]["transcript_segments"]
    assert len(segments) == 1000
    # 完整顺序：按 ordinal 递增，文本与时间逐段对齐。
    assert [segment["text"] for segment in segments] == [f"segment {index}" for index in range(1000)]
    assert [segment["start_seconds"] for segment in segments] == [index * 2.0 for index in range(1000)]
    assert [segment["end_seconds"] for segment in segments] == [index * 2.0 + 2.0 for index in range(1000)]
