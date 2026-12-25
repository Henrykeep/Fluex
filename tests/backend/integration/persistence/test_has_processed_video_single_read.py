"""系列对话门禁只做存在性查询，不加载系列视频卡片。"""

import json
from types import SimpleNamespace

from sqlalchemy import event, text

from backend.agent.memory.context import AgentContext
from backend.api.routes.agent import _resolve_summary_block_message

_BLOCK_MESSAGE = "当前系列尚未生成 AI 概况，请先生成至少一个视频概况后再进行对话。"


def _seed_summary(mysql_sessions, *, video_id: str) -> None:
    with mysql_sessions.begin() as session:
        session.execute(text("""INSERT INTO summaries (video_id,content_version,title,markdown,payload,content_format_version)
            VALUES (:video,1,'Video','# Video',:payload,1)"""),
            {"video": video_id, "payload": json.dumps({"chapters": []})})


def _record(engine):
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    return statements, lambda: event.remove(engine, "before_cursor_execute", record)


def _gate(workspace, series_id: str):
    container = SimpleNamespace(linked_series_workspace=workspace)
    context = AgentContext(session_id="session", scope_type="series", series_id=series_id)
    return _resolve_summary_block_message(context, container)


def test_series_gate_uses_a_single_existence_read(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    _seed_summary(mysql_sessions, video_id=video_id)

    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        message = _gate(workspace, series_id)
    finally:
        stop()

    assert message is None
    selects = [item for item in statements if item.lstrip().upper().startswith("SELECT")]
    assert len(selects) == 1
    assert "transcript_segments" not in selects[0]


def test_series_gate_blocks_a_series_without_summaries(stored_video):
    workspace, series_id, _ = stored_video

    assert _gate(workspace, series_id) == _BLOCK_MESSAGE


def test_series_gate_blocks_unpublished_and_deleted_series(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    _seed_summary(mysql_sessions, video_id=video_id)

    with mysql_sessions.begin() as session:
        session.execute(text("UPDATE series SET import_published=0 WHERE id=:series"), {"series": series_id})
    assert _gate(workspace, series_id) == _BLOCK_MESSAGE

    with mysql_sessions.begin() as session:
        session.execute(text("UPDATE series SET import_published=1,deleted_at=NOW() WHERE id=:series"), {"series": series_id})
    assert _gate(workspace, series_id) == _BLOCK_MESSAGE
