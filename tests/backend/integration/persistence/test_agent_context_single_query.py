"""Agent 视频会话上下文用一条查询取回标题、章节与工具状态。"""

import json

import pytest
from sqlalchemy import event, text

from backend.core.ids import new_ulid
from backend.video_summary.agent_adapter import WorkspaceAgentContextLoader


def _record(engine):
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    return statements, lambda: event.remove(engine, "before_cursor_execute", record)


def _selects(statements):
    return [item for item in statements if item.lstrip().upper().startswith("SELECT")]


def _seed_artifacts(mysql_sessions, *, video_id: str) -> None:
    chapters = [
        {"title": "Intro", "summary": "Opening", "start_seconds": 0, "end_seconds": 10},
        {"title": "  "},
        {"title": " Recap ", "start_seconds": 10},
    ]
    with mysql_sessions.begin() as session:
        session.execute(text("""INSERT INTO summaries (video_id,content_version,title,markdown,payload,content_format_version)
            VALUES (:video,1,'Summary','# Summary',:payload,1)"""),
            {"video": video_id, "payload": json.dumps({"chapters": chapters})})
        session.execute(text("INSERT INTO transcripts (video_id,content_version,language,source_type) VALUES (:video,1,'zh','asr')"),
            {"video": video_id})
        session.execute(text("""INSERT INTO knowledge_cards (id,video_id,ordinal,title,kind,summary,details,tags,keywords,related_card_ids)
            VALUES (:id,:video,0,'Card','concept','Summary','Details',:tags,:keywords,:related)"""),
            {"id": new_ulid(), "video": video_id, "tags": json.dumps([]),
             "keywords": json.dumps([]), "related": json.dumps([])})
        session.execute(text("""INSERT INTO notes (id,video_id,title,content,source,row_version,created_at,updated_at)
            VALUES (:id,:video,'Note','Body','manual',1,NOW(),NOW())"""),
            {"id": new_ulid(), "video": video_id})


def test_agent_video_context_reads_one_query(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    _seed_artifacts(mysql_sessions, video_id=video_id)

    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        context = WorkspaceAgentContextLoader(workspace).load(f"video|{series_id}|{video_id}::conversation")
    finally:
        stop()

    selects = _selects(statements)
    assert len(selects) == 1
    assert "FROM workspaces" in selects[0]
    assert context.workspace_title == "Test workspace"
    assert context.series_title == "Series"
    assert context.video_title == "Video"
    assert context.chapter_titles == ["Intro", "Recap"]
    assert context.overview.available and context.overview.generated
    assert context.knowledge_cards.generated
    assert context.notes.generated
    assert context.preview.available and context.preview.status == "ready"


def test_agent_video_context_missing_video_keeps_the_fallback(stored_video):
    workspace, series_id, _ = stored_video

    context = WorkspaceAgentContextLoader(workspace).load(f"video|{series_id}|missing::conversation")

    assert context.video_title == "missing"
    assert context.chapter_titles == []
    assert context.overview.available is False and context.overview.generated is False


def test_agent_video_context_missing_series_raises(stored_video):
    workspace, _, video_id = stored_video

    with pytest.raises(RuntimeError):
        WorkspaceAgentContextLoader(workspace).load(f"video|missing-series|{video_id}::conversation")


def test_agent_video_context_requires_a_published_series(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    with mysql_sessions.begin() as session:
        session.execute(text("UPDATE series SET import_published=0 WHERE id=:series"), {"series": series_id})

    with pytest.raises(RuntimeError):
        WorkspaceAgentContextLoader(workspace).load(f"video|{series_id}|{video_id}::conversation")
