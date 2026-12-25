"""总结存在性判断只查一行，不加载章节、转写或正文。"""

import json

from sqlalchemy import event, text


def _record(engine):
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    return statements, lambda: event.remove(engine, "before_cursor_execute", record)


def test_has_video_summary_reads_one_row_without_content(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    assert workspace.has_video_summary(series_id, video_id) is False

    with mysql_sessions.begin() as session:
        session.execute(text("""INSERT INTO summaries (video_id,content_version,title,markdown,payload,content_format_version)
            VALUES (:video,1,'Summary','# Summary',:payload,1)"""),
            {"video": video_id, "payload": json.dumps({"chapters": []})})

    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        assert workspace.has_video_summary(series_id, video_id) is True
    finally:
        stop()

    selects = [item for item in statements if item.lstrip().upper().startswith("SELECT")]
    assert len(selects) == 1
    assert "transcript_segments" not in selects[0]
    assert "payload" not in selects[0]


def test_has_video_summary_is_false_for_unknown_video(stored_video):
    workspace, series_id, _video_id = stored_video
    assert workspace.has_video_summary(series_id, "missing-video") is False
