"""prepare_series_context 每个 graph run 只加载一次系列视频卡片。"""

import json

from sqlalchemy import event, text

from backend.agent_graph.runtime.nodes import build_prepare_series_context_node
from backend.core.ids import new_ulid


def _seed_ready_video(mysql_sessions, *, video_id: str) -> None:
    with mysql_sessions.begin() as session:
        session.execute(text("""INSERT INTO summaries (video_id,content_version,title,markdown,payload,content_format_version)
            VALUES (:video,1,'Video','# Video',:payload,1)"""),
            {"video": video_id, "payload": json.dumps({"one_sentence_summary": "One line."})})
        session.execute(text("INSERT INTO transcripts (video_id,content_version,language,source_type) VALUES (:video,1,'zh','asr')"),
            {"video": video_id})
        session.execute(text("""INSERT INTO transcript_segments (id,video_id,content_version,ordinal,start_ms,end_ms,text)
            VALUES (:id,:video,1,0,0,2000,'first words')"""),
            {"id": new_ulid(), "video": video_id})


def _seed_series_catalog(mysql_sessions, *, series_id: str) -> None:
    with mysql_sessions.begin() as session:
        session.execute(text("""INSERT INTO series_catalogs (series_id,payload,created_at,updated_at)
            VALUES (:series,CAST(:payload AS JSON),NOW(),NOW())"""),
            {"series": series_id, "payload": json.dumps({"series_id": series_id, "series_title": "Series", "videos": []})})


def _record(engine):
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    return statements, lambda: event.remove(engine, "before_cursor_execute", record)


def test_prepare_series_context_loads_the_series_cards_once(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    _seed_ready_video(mysql_sessions, video_id=video_id)
    _seed_series_catalog(mysql_sessions, series_id=series_id)
    node = build_prepare_series_context_node(
        workspace=workspace,
        context_window_tokens=100_000,
        reserved_output_tokens=0,
    )

    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        next_state = node({"series_id": series_id, "user_message": "hi"})
    finally:
        stop()

    series_reads = [item for item in statements if "linked_series_metadata" in item]
    assert len(series_reads) == 1
    assert next_state["series_context_mode"] == "full_series"
    assert [item["source_type"] for item in next_state["retrieval_results"]] == [
        "summary_global",
        "transcript_full",
    ]
