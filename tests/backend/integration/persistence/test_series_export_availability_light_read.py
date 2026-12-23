"""系列导出可用性检查不再加载全文转写。"""

import json

from sqlalchemy import event, text

from backend.core.ids import new_ulid
from backend.video_summary.library.usecases import ExportSeriesArchive


def _seed_ready_video(mysql_sessions, *, video_id: str) -> None:
    with mysql_sessions.begin() as session:
        session.execute(text("""INSERT INTO summaries (video_id,content_version,title,markdown,payload,content_format_version)
            VALUES (:video,1,'Video','# Video',:payload,1)"""),
            {"video": video_id, "payload": json.dumps({"one_sentence_summary": "One line.", "chapters": []})})
        session.execute(text("INSERT INTO transcripts (video_id,content_version,language,source_type) VALUES (:video,1,'zh','asr')"),
            {"video": video_id})
        session.execute(text("""INSERT INTO transcript_segments (id,video_id,content_version,ordinal,start_ms,end_ms,text)
            VALUES (:id,:video,1,0,0,2000,'first words')"""),
            {"id": new_ulid(), "video": video_id})


def _record(engine):
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    return statements, lambda: event.remove(engine, "before_cursor_execute", record)


def test_export_availability_reads_existence_without_full_transcripts(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    _seed_ready_video(mysql_sessions, video_id=video_id)

    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        availability = ExportSeriesArchive(workspace).availability(series_id)
    finally:
        stop()

    mixed = next(item for item in availability if item.kind == "mixed")
    assert (mixed.available, mixed.total) == (1, 1)
    # 只有 srt 可用性仍需要转写片段；mixed 不再加载段落，也不再读取总结 payload。
    assert len([item for item in statements if "transcript_segments" in item]) == 1
    assert not any("su.payload" in item for item in statements)
