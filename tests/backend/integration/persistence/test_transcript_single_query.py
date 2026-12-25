"""转写读取把归属校验与分片查询合并为单条 SELECT。"""

from sqlalchemy import event, text

from backend.core.ids import new_ulid


def _seed_transcript(
    mysql_sessions,
    *,
    video_id: str,
    segments: int = 3,
    duration_ms: int | None = 6000,
) -> None:
    with mysql_sessions.begin() as session:
        session.execute(text("""INSERT INTO transcripts (video_id,content_version,language,source_type,duration_ms)
            VALUES (:video,1,'zh','faster_whisper',:duration)"""), {"video": video_id, "duration": duration_ms})
        for ordinal in range(segments):
            session.execute(text("""INSERT INTO transcript_segments (id,video_id,content_version,ordinal,start_ms,end_ms,text)
                VALUES (:id,:video,1,:ordinal,:start,:end,:body)"""),
                {"id": new_ulid(), "video": video_id, "ordinal": ordinal,
                 "start": ordinal * 2000, "end": (ordinal + 1) * 2000, "body": f"segment {ordinal}"})


def _record(engine):
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    return statements, lambda: event.remove(engine, "before_cursor_execute", record)


def _selects(statements):
    return [item for item in statements if item.lstrip().upper().startswith("SELECT")]


def test_transcript_reads_header_and_segments_in_one_query(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    _seed_transcript(mysql_sessions, video_id=video_id)
    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        transcript = workspace.get_video_transcript(series_id, video_id)
    finally:
        stop()

    selects = _selects(statements)
    assert len(selects) == 1
    assert "transcript_segments" in selects[0]
    assert transcript is not None
    assert transcript.title == "Video"
    assert transcript.duration_seconds == 6.0
    assert [segment.text for segment in transcript.segments] == ["segment 0", "segment 1", "segment 2"]
    assert [(segment.start_seconds, segment.end_seconds) for segment in transcript.segments] == [
        (0.0, 2.0), (2.0, 4.0), (4.0, 6.0),
    ]


def test_transcript_without_segments_returns_an_empty_list(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    _seed_transcript(mysql_sessions, video_id=video_id, segments=0, duration_ms=None)

    transcript = workspace.get_video_transcript(series_id, video_id)

    assert transcript is not None
    assert transcript.duration_seconds is None
    assert transcript.segments == []


def test_transcript_missing_returns_none(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video

    assert workspace.get_video_transcript(series_id, video_id) is None


def test_transcript_is_hidden_for_deleted_video(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    _seed_transcript(mysql_sessions, video_id=video_id)
    with mysql_sessions.begin() as session:
        session.execute(text("UPDATE videos SET deleted_at=NOW() WHERE id=:video"), {"video": video_id})

    assert workspace.get_video_transcript(series_id, video_id) is None


def test_transcript_is_hidden_for_other_series(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    _seed_transcript(mysql_sessions, video_id=video_id)

    assert workspace.get_video_transcript(new_ulid(), video_id) is None
