"""RAG 文本源按文档批量写入 chunk，而不是每个 chunk 一次往返。"""

import json

from sqlalchemy import event, select, text

from backend.core.ids import new_ulid
from backend.video_summary.infrastructure.persistence.models import Summary
from backend.video_summary.infrastructure.persistence.sql_rag_source import SqlRagSourceRepository


def test_refresh_video_batches_chunk_inserts_per_document(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    with mysql_sessions.begin() as session:
        session.execute(text("INSERT INTO transcripts (video_id,content_version,language,source_type) "
            "VALUES (:video,1,'zh','asr')"), {"video": video_id})
        for ordinal in range(20):
            session.execute(text("INSERT INTO transcript_segments (id,video_id,content_version,ordinal,start_ms,end_ms,text) "
                "VALUES (:id,:video,1,:ordinal,:start,:end,:text)"),
                {"id": new_ulid(), "video": video_id, "ordinal": ordinal,
                 "start": ordinal * 1000, "end": ordinal * 1000 + 1000, "text": f"segment {ordinal}"})
        session.add(Summary(video_id=video_id, content_version=1, title="Summary",
            markdown="Content", payload={}, content_format_version=1))
    engine = mysql_sessions.kw["bind"]
    statements = []
    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append((statement, executemany))
    event.listen(engine, "before_cursor_execute", record)
    try:
        count = SqlRagSourceRepository(mysql_sessions).refresh_video(
            workspace_id=workspace.workspace_id, series_id=series_id, video_id=video_id)
    finally:
        event.remove(engine, "before_cursor_execute", record)

    chunk_inserts = [item for item in statements if item[0].startswith("INSERT INTO rag_chunks")]
    assert count == 21
    assert len(chunk_inserts) == 2
    with mysql_sessions() as session:
        rows = session.execute(text("""SELECT c.ordinal,c.metadata FROM rag_chunks c
            JOIN rag_documents d ON d.id=c.document_id WHERE d.video_id=:video"""), {"video": video_id}).mappings().all()
    assert len(rows) == 21
    metadata = [json.loads(row["metadata"]) if isinstance(row["metadata"], str) else row["metadata"] for row in rows]
    assert sum(item.get("source_family") == "transcript" for item in metadata) == 20
    assert sum(item.get("source_family") == "summary" for item in metadata) == 1
