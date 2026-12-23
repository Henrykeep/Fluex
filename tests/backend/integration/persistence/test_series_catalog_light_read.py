"""系列目录构建只读总结 payload，不再逐视频加载全文转写。"""

import json

from sqlalchemy import event, text

from backend.core.ids import new_ulid
from backend.video_summary.infrastructure.persistence.control_plane_repository import SqlControlPlaneRepository
from backend.video_summary.library.usecases.series_synopsis_generation import build_series_catalog_payload

_PAYLOAD = {
    "one_sentence_summary": "One line.",
    "chapters": [
        {"title": "Chapter A", "summary": "Body A", "start_seconds": 0, "end_seconds": 5},
        {"title": "", "summary": "Body B", "start_seconds": 5, "end_seconds": 9},
    ],
}


def _seed_summary(mysql_sessions, *, video_id: str, title: str) -> None:
    with mysql_sessions.begin() as session:
        session.execute(text("""INSERT INTO summaries (video_id,content_version,title,markdown,payload,content_format_version)
            VALUES (:video,1,:title,'# Summary',:payload,1)"""),
            {"video": video_id, "title": title, "payload": json.dumps(_PAYLOAD)})
        session.execute(text("""INSERT INTO transcript_segments (id,video_id,content_version,ordinal,start_ms,end_ms,text)
            VALUES (:id,:video,1,0,0,2000,'first words')"""),
            {"id": new_ulid(), "video": video_id})


def _record(engine):
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    return statements, lambda: event.remove(engine, "before_cursor_execute", record)


def test_series_catalog_reads_summary_rows_without_transcripts(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    control = SqlControlPlaneRepository(mysql_sessions)
    second_video_id = control.create_video(series_id=series_id, title="Video 2", source_kind="local")
    _seed_summary(mysql_sessions, video_id=video_id, title="Summary One")
    _seed_summary(mysql_sessions, video_id=second_video_id, title="Summary Two")

    statements, stop = _record(mysql_sessions.kw["bind"])
    try:
        catalog = build_series_catalog_payload(workspace, series_id)
    finally:
        stop()

    selects = [item for item in statements if item.lstrip().upper().startswith("SELECT")]
    assert not any("transcript_segments" in item for item in selects)
    assert len(selects) == 4  # 系列/视频 2 条（封面已并入视频查询）+ 每个视频 1 条总结行
    assert catalog["series_title"] == "Series"
    entries = {entry["video_id"]: entry for entry in catalog["videos"]}
    assert set(entries) == {video_id, second_video_id}
    one = entries[video_id]
    assert (one["title"], one["one_sentence_summary"]) == ("Summary One", "One line.")
    assert one["chapter_titles"] == ["Chapter A"]
    assert entries[second_video_id]["title"] == "Summary Two"


def test_series_catalog_keeps_video_titles_without_summaries(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    _seed_summary(mysql_sessions, video_id=video_id, title="Summary One")
    control = SqlControlPlaneRepository(mysql_sessions)
    bare_video_id = control.create_video(series_id=series_id, title="Bare Video", source_kind="local")

    catalog = build_series_catalog_payload(workspace, series_id)

    entries = {entry["video_id"]: entry for entry in catalog["videos"]}
    assert entries[bare_video_id]["title"] == "Bare Video"
    assert entries[bare_video_id]["one_sentence_summary"] == ""
    assert entries[bare_video_id]["chapter_titles"] == []
