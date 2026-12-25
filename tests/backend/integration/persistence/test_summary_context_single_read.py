"""Agent 上下文的总结读取只查 payload，不展开章节转写。"""

import json

from sqlalchemy import event, text

from backend.core.ids import new_ulid

_PAYLOAD = {
    "one_sentence_summary": "一句话",
    "chapters": [{"title": "Intro", "summary": "Body", "start_seconds": 0, "end_seconds": 5}],
}


def _seed_summary(mysql_sessions, *, video_id: str) -> None:
    with mysql_sessions.begin() as session:
        session.execute(text("""INSERT INTO summaries (video_id,content_version,title,markdown,payload,content_format_version)
            VALUES (:video,1,'Summary Title','# Summary',:payload,1)"""),
            {"video": video_id, "payload": json.dumps(_PAYLOAD)})
        session.execute(text("""INSERT INTO transcript_segments (id,video_id,content_version,ordinal,start_ms,end_ms,text)
            VALUES (:id,:video,1,0,0,2000,'first words')"""),
            {"id": new_ulid(), "video": video_id})


def _record(engine):
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    return statements, lambda: event.remove(engine, "before_cursor_execute", record)


def test_summary_context_reads_one_row_without_transcript(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    _seed_summary(mysql_sessions, video_id=video_id)
    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        summary = workspace.get_video_summary_context(series_id, video_id)
    finally:
        stop()

    selects = [item for item in statements if item.lstrip().upper().startswith("SELECT")]
    assert len(selects) == 1
    assert "transcript_segments" not in selects[0]
    assert summary.title == "Summary Title"
    chapter = summary.summary["chapters"][0]
    assert chapter == {"title": "Intro", "summary": "Body", "start_seconds": 0, "end_seconds": 5}


def test_summary_context_is_none_without_summary(stored_video):
    workspace, series_id, video_id = stored_video
    assert workspace.get_video_summary_context(series_id, video_id) is None
