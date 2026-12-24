"""get_video_summary 工具用轻量总结读取，不再加载转写分片。"""

import json

from sqlalchemy import event, text

from backend.agent.memory.context import AgentContext
from backend.agent.schemas.tool_calls import GetVideoSummaryCall
from backend.core.ids import new_ulid
from backend.video_summary.tools.library_info import create_get_video_summary_handler

_PAYLOAD = {
    "one_sentence_summary": "One line.",
    "core_problem": "Core problem.",
    "key_takeaways": ["takeaway"],
    "chapters": [
        {
            "id": "chapter-a",
            "title": "Chapter A",
            "summary": "Body A",
            "key_points": ["first"],
            "start_seconds": 0,
            "end_seconds": 5,
        }
    ],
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


def _selects(statements):
    return [item for item in statements if item.lstrip().upper().startswith("SELECT")]


def _context(series_id: str) -> AgentContext:
    return AgentContext(
        session_id=f"series|{series_id}",
        workspace_title="Workspace",
        scope_type="series",
        series_id=series_id,
    )


def test_video_summary_tool_reads_payload_without_transcript_segments(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    _seed_summary(mysql_sessions, video_id=video_id)
    handler = create_get_video_summary_handler(workspace)

    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        result = handler(GetVideoSummaryCall(video_id=video_id), _context(series_id))
    finally:
        stop()

    selects = _selects(statements)
    assert len(selects) == 1
    assert not any("transcript_segments" in item for item in selects)
    assert result.status == "ok"
    assert result.payload == {
        "series_id": series_id,
        "video_id": video_id,
        "title": "Summary Title",
        "generated": True,
        "one_sentence_summary": "One line.",
        "core_problem": "Core problem.",
        "key_takeaways": ["takeaway"],
        "chapters": [
            {
                "chapter_id": "chapter-a",
                "title": "Chapter A",
                "summary": "Body A",
                "key_points": ["first"],
                "start_seconds": 0,
                "end_seconds": 5,
            }
        ],
    }


def test_video_summary_tool_reports_missing_summary(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    handler = create_get_video_summary_handler(workspace)

    result = handler(GetVideoSummaryCall(video_id=video_id), _context(series_id))

    assert result.status == "not_found"
    assert result.payload == {"series_id": series_id, "video_id": video_id, "generated": False}
