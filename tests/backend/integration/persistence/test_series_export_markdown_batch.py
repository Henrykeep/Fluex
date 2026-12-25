"""系列导出 Markdown 批量用例：一次系列级读取渲染每视频导出，与逐视频导出逐字段一致。"""

import json

from sqlalchemy import event, text

from backend.core.ids import new_ulid
from backend.video_summary.generation.renderers import render_markdown
from backend.video_summary.infrastructure.persistence.control_plane_repository import SqlControlPlaneRepository
from backend.video_summary.library.markdown_exports import (
    render_knowledge_cards_markdown,
    render_mixed_overview_markdown,
    render_notes_markdown,
    render_transcript_markdown,
)
from backend.video_summary.library.usecases.series_exports import RenderSeriesExportMarkdown

_SUMMARY_PAYLOAD = {
    "title": "视频总结",
    "one_sentence_summary": "一句话总结",
    "core_problem": "核心问题",
    "chapters": [
        {"id": "c1", "title": "Intro", "summary": "Opening", "key_points": ["point"],
         "start_seconds": 0, "end_seconds": 10},
    ],
    "key_takeaways": ["takeaway"],
}


def _record(engine):
    statements = []

    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", record)
    return statements, lambda: event.remove(engine, "before_cursor_execute", record)


def _seed_artifacts(mysql_sessions, *, video_id: str) -> None:
    with mysql_sessions.begin() as session:
        session.execute(text("""INSERT INTO summaries (video_id,content_version,title,markdown,payload,content_format_version)
            VALUES (:video,1,'视频总结','# Summary',:payload,1)"""),
            {"video": video_id, "payload": json.dumps(_SUMMARY_PAYLOAD)})
        session.execute(text("INSERT INTO transcripts (video_id,content_version,language,source_type) VALUES (:video,1,'zh','asr')"),
            {"video": video_id})
        session.execute(text("""INSERT INTO transcript_segments (id,video_id,content_version,ordinal,start_ms,end_ms,text)
            VALUES (:id,:video,1,0,0,10000,'hello')"""), {"id": new_ulid(), "video": video_id})
        session.execute(text("""INSERT INTO knowledge_cards (id,video_id,ordinal,title,kind,summary,details,tags,keywords,related_card_ids)
            VALUES (:id,:video,0,'Card','concept','Summary','Details',:tags,:keywords,:related)"""),
            {"id": new_ulid(), "video": video_id, "tags": json.dumps(["tag"]),
             "keywords": json.dumps(["keyword"]), "related": json.dumps([])})
        session.execute(text("""INSERT INTO notes (id,video_id,title,content,source,row_version,created_at,updated_at)
            VALUES (:id,:video,'Note','Body','manual',1,NOW(),NOW())"""),
            {"id": new_ulid(), "video": video_id})


def _seed_transcript(mysql_sessions, *, video_id: str) -> None:
    with mysql_sessions.begin() as session:
        session.execute(text("INSERT INTO transcripts (video_id,content_version,language,source_type) VALUES (:video,1,'zh','asr')"),
            {"video": video_id})
        session.execute(text("""INSERT INTO transcript_segments (id,video_id,content_version,ordinal,start_ms,end_ms,text)
            VALUES (:id,:video,1,0,0,5000,'only transcript')"""), {"id": new_ulid(), "video": video_id})


def _transcript_payload(transcript):
    return {
        "title": transcript.title,
        "duration_seconds": transcript.duration_seconds,
        "segments": [
            {"start_seconds": segment.start_seconds, "end_seconds": segment.end_seconds, "text": segment.text}
            for segment in transcript.segments
        ],
    }


def _per_video_markdown(workspace, series_id, video_id, kind):
    """与逐视频导出端点相同的读取与渲染路径。"""
    if kind == "summary":
        return render_markdown(workspace.get_video_summary(series_id, video_id).summary)
    if kind == "transcript":
        return render_transcript_markdown(_transcript_payload(workspace.get_video_transcript(series_id, video_id)))
    if kind == "mixed":
        return render_mixed_overview_markdown(
            workspace.get_video_summary(series_id, video_id).summary,
            _transcript_payload(workspace.get_video_transcript(series_id, video_id)),
        )
    if kind == "knowledge-cards":
        cards = workspace.get_video_knowledge_cards(series_id, video_id)
        return render_knowledge_cards_markdown({"title": cards.title, "cards": [item.__dict__ for item in cards.cards]})
    notes = workspace.get_video_notes(series_id, video_id)
    return render_notes_markdown(notes.title, {"notes": [item.__dict__ for item in notes.notes]})


def _statement_budgets():
    # get_series 1 条 + 类型对应的系列级批量读取条数。
    return {"summary": 2, "transcript": 3, "mixed": 3, "knowledge-cards": 2, "notes": 2}


def _missing_detail(kind, series_id, video_id):
    """与对应逐视频导出端点的 404 detail 文案。"""
    return {
        "summary": f"summary markdown not found for video '{series_id}/{video_id}'",
        "transcript": f"transcript not found for video '{series_id}/{video_id}'",
        "mixed": f"summary not found for video '{series_id}/{video_id}'",
        "knowledge-cards": f"knowledge cards not found for video '{series_id}/{video_id}'",
        "notes": f"notes not found for video '{series_id}/{video_id}'",
    }[kind]


def test_series_export_markdown_matches_per_video_exports(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    control = SqlControlPlaneRepository(mysql_sessions)
    empty_video_id = control.create_video(series_id=series_id, title="Second", source_kind="local")
    transcript_only_id = control.create_video(series_id=series_id, title="Third", source_kind="local")
    _seed_artifacts(mysql_sessions, video_id=video_id)
    _seed_transcript(mysql_sessions, video_id=transcript_only_id)

    for kind, budget in _statement_budgets().items():
        statements, stop = _record(mysql_sessions.kw["bind"])
        try:
            items = RenderSeriesExportMarkdown(workspace).run(series_id, kind)
        finally:
            stop()

        by_id = {item.video_id: item for item in items}
        assert set(by_id) == {video_id, empty_video_id, transcript_only_id}
        seeded = by_id[video_id]
        assert seeded.status == "exported"
        assert seeded.markdown == _per_video_markdown(workspace, series_id, video_id, kind)
        empty = by_id[empty_video_id]
        assert empty.status == "missing"
        assert empty.markdown is None
        assert empty.error == _missing_detail(kind, series_id, empty_video_id)
        transcript_only = by_id[transcript_only_id]
        if kind == "transcript":
            # transcript.md 只要求转写存在，与总结是否生成无关。
            assert transcript_only.status == "exported"
            assert transcript_only.markdown == _per_video_markdown(workspace, series_id, transcript_only_id, kind)
        else:
            assert transcript_only.status == "missing"
            assert transcript_only.error == _missing_detail(kind, series_id, transcript_only_id)
        # 每类导出固定条数的系列级 SELECT，与视频数量无关。
        selects = [item for item in statements if item.lstrip().upper().startswith("SELECT")]
        assert len(selects) == budget, (kind, selects)


def test_series_export_markdown_filters_unknown_and_unselected_videos(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    other_id = SqlControlPlaneRepository(mysql_sessions).create_video(
        series_id=series_id, title="Second", source_kind="local")
    _seed_artifacts(mysql_sessions, video_id=video_id)

    items = RenderSeriesExportMarkdown(workspace).run(series_id, "summary", [video_id, "missing-video"])

    assert [item.video_id for item in items] == [video_id]
    assert items[0].status == "exported"
    all_items = RenderSeriesExportMarkdown(workspace).run(series_id, "summary", [other_id])
    assert [item.status for item in all_items] == ["missing"]
