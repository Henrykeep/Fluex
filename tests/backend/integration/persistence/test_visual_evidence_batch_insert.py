"""AI 摘要截图证据整批一次 executemany 写入，而不是每帧一次数据库往返。"""

from sqlalchemy import event, text

from backend.video_summary.library.models import AiSummaryVisualEvidenceDTO


def test_save_video_ai_summary_visual_evidence_writes_one_batch(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    frames = [AiSummaryVisualEvidenceDTO(timestamp_seconds=index + 0.5, text=f"frame {index}") for index in range(5)]
    engine = mysql_sessions.kw["bind"]
    statements = []
    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)
    event.listen(engine, "before_cursor_execute", record)
    try:
        workspace.save_video_ai_summary_visual_evidence(series_id, video_id, frames=frames)
    finally:
        event.remove(engine, "before_cursor_execute", record)

    inserts = [item for item in statements if item.startswith("INSERT INTO ai_summary_visual_evidence (")]
    assert len(inserts) == 1
    with mysql_sessions() as session:
        rows = session.execute(text("""SELECT ordinal,timestamp_ms,text FROM ai_summary_visual_evidence
            WHERE video_id=:video ORDER BY ordinal"""), {"video": video_id}).mappings().all()
    assert [row["ordinal"] for row in rows] == list(range(5))
    assert [row["timestamp_ms"] for row in rows] == [500, 1500, 2500, 3500, 4500]
    assert [row["text"] for row in rows] == [f"frame {index}" for index in range(5)]
