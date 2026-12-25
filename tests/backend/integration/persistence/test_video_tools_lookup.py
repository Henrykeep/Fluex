"""The per-video tools projection reports presence without hydrating artifact payloads."""

from __future__ import annotations

from contextlib import ExitStack
from unittest.mock import patch

from sqlalchemy import event, text

from backend.core.ids import new_ulid
from backend.video_summary.infrastructure.persistence.models import (
    CoursewareDeck,
    KnowledgeCard,
    MediaObject,
    Mindmap,
    StudyPlan,
    Summary,
    Transcript,
    TranscriptSegment,
)


def _seed_artifacts(mysql_sessions, video_id: str) -> None:
    with mysql_sessions.begin() as session:
        session.add(Summary(
            video_id=video_id, content_version=1, title="Video", markdown="# Video",
            payload={"chapters": []}, content_format_version=1,
        ))
        session.add(Transcript(
            video_id=video_id, content_version=1, language="zh", source_type="asr", duration_ms=1_000,
        ))
        session.add(TranscriptSegment(
            id=new_ulid(), video_id=video_id, content_version=1, ordinal=0,
            start_ms=0, end_ms=1_000, text="hello",
        ))
        session.add(KnowledgeCard(
            id=new_ulid(), video_id=video_id, ordinal=0, title="Card", kind="concept",
            summary="summary", details="details", tags=[], keywords=[], related_card_ids=[],
        ))
        session.add(Mindmap(
            id=new_ulid(), video_id=video_id, content_version=1, title="Mindmap",
            payload={"nodes": []}, row_version=1,
        ))
        session.add(StudyPlan(
            id=new_ulid(), video_id=video_id, content_version=1, title="Plan",
            payload={"sessions": []},
        ))
        session.add(CoursewareDeck(
            id=new_ulid(), video_id=video_id, content_version=1, title="Deck",
            payload={"slides": []},
        ))


def test_tools_report_pending_artifacts_for_a_bare_video(stored_video):
    workspace, series_id, video_id = stored_video

    tools = workspace.get_video_workspace_tools(series_id, video_id)

    assert (tools.overview.generated, tools.overview.status) == (False, "pending")
    assert (tools.ai_summary.generated, tools.ai_summary.status) == (False, "pending")
    assert (tools.knowledge_cards.available, tools.knowledge_cards.generated, tools.knowledge_cards.status) == (False, False, "blocked")
    assert (tools.mindmap.available, tools.mindmap.generated, tools.mindmap.status) == (False, False, "blocked")
    assert (tools.notes.generated, tools.notes.status) == (False, "ready")
    assert (tools.preview.available, tools.preview.status) == (True, "ready")
    assert tools.preview.preview_url.endswith(f"/api/videos/{series_id}/{video_id}/preview")
    assert tools.preview.subtitle_url is None
    assert (tools.study_plan.available, tools.study_plan.status) == (False, "blocked")
    assert (tools.courseware.available, tools.courseware.generated, tools.courseware.status) == (True, False, "available")


def test_tools_report_generated_artifacts(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    _seed_artifacts(mysql_sessions, video_id)
    workspace.save_video_ai_summary(series_id, video_id, title="AI", content="content")
    workspace.create_video_note(series_id, video_id, title="Note", content="content", source="manual")

    tools = workspace.get_video_workspace_tools(series_id, video_id)

    assert (tools.overview.generated, tools.overview.status) == (True, "ready")
    assert (tools.ai_summary.generated, tools.ai_summary.status) == (True, "ready")
    assert (tools.knowledge_cards.available, tools.knowledge_cards.generated, tools.knowledge_cards.status) == (True, True, "ready")
    assert (tools.mindmap.available, tools.mindmap.generated, tools.mindmap.status) == (True, True, "ready")
    assert (tools.notes.generated, tools.notes.status) == (True, "ready")
    assert tools.preview.subtitle_url.endswith(f"/api/videos/{series_id}/{video_id}/subtitles.vtt")
    assert (tools.study_plan.available, tools.study_plan.generated, tools.study_plan.status) == (True, True, "ready")
    assert (tools.courseware.available, tools.courseware.generated, tools.courseware.status) == (True, True, "ready")


def test_tools_report_source_released_courseware_when_only_artifacts_remain(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    with mysql_sessions.begin() as session:
        session.execute(text("DELETE FROM external_media_references WHERE video_id=:video"), {"video": video_id})
        session.add(Summary(
            video_id=video_id, content_version=1, title="Video", markdown="# Video",
            payload={"chapters": []}, content_format_version=1,
        ))

    tools = workspace.get_video_workspace_tools(series_id, video_id)

    assert (tools.preview.available, tools.preview.status, tools.preview.preview_url) == (False, "unavailable", None)
    assert tools.preview.subtitle_url is None
    assert (tools.knowledge_cards.available, tools.knowledge_cards.status) == (True, "available")
    assert (tools.mindmap.available, tools.mindmap.status) == (True, "available")
    assert (tools.study_plan.available, tools.study_plan.status) == (True, "available")
    assert (tools.courseware.available, tools.courseware.status) == (False, "source_released")


def test_tools_report_audio_only_courseware(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    with mysql_sessions.begin() as session:
        session.add(MediaObject(
            id=new_ulid(), video_id=video_id, blob_key=f"tests/{video_id}/source.mp3",
            media_type="audio/mpeg", byte_size=1, sha256="m" * 64, state="ready",
        ))

    tools = workspace.get_video_workspace_tools(series_id, video_id)

    assert tools.preview.available is True
    assert (tools.courseware.available, tools.courseware.status) == (False, "audio_only")


def test_tools_ignore_a_non_ready_ai_summary(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    with mysql_sessions.begin() as session:
        session.execute(text("""INSERT INTO ai_summaries (video_id,title,content,citations,status,created_at,updated_at)
            VALUES (:video,'AI','content',CAST('[]' AS JSON),'failed',NOW(),NOW())"""), {"video": video_id})

    tools = workspace.get_video_workspace_tools(series_id, video_id)

    assert (tools.ai_summary.generated, tools.ai_summary.status) == (False, "pending")


def test_tools_ignore_agent_and_deleted_notes(stored_video):
    workspace, series_id, video_id = stored_video
    workspace.create_video_note(series_id, video_id, title="Agent", content="content", source="agent")
    manual = workspace.create_video_note(series_id, video_id, title="Manual", content="content", source="manual")
    assert workspace.delete_video_note(series_id, video_id, manual.id) is True

    tools = workspace.get_video_workspace_tools(series_id, video_id)

    assert (tools.notes.generated, tools.notes.status) == (False, "ready")


def test_tools_ignore_a_non_ready_media_object(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    with mysql_sessions.begin() as session:
        session.execute(text("DELETE FROM external_media_references WHERE video_id=:video"), {"video": video_id})
        session.add(MediaObject(
            id=new_ulid(), video_id=video_id, blob_key=f"tests/{video_id}/source.mp3",
            media_type="audio/mpeg", byte_size=1, sha256="p" * 64, state="pending",
        ))

    tools = workspace.get_video_workspace_tools(series_id, video_id)

    assert (tools.preview.available, tools.preview.status) == (False, "unavailable")
    assert (tools.courseware.available, tools.courseware.status) == (False, "blocked")


def test_tools_do_not_hydrate_every_artifact(stored_video):
    workspace, series_id, video_id = stored_video
    hydrators = (
        "get_video_title", "has_source_media", "is_audio_only_media",
        "get_video_summary", "get_video_transcript", "get_video_knowledge_cards",
        "get_video_mindmap", "get_video_ai_summary", "get_video_study_plan",
        "get_video_courseware", "get_video_notes",
    )

    with ExitStack() as stack:
        for name in hydrators:
            stack.enter_context(patch.object(workspace, name, side_effect=AssertionError(name)))
        tools = workspace.get_video_workspace_tools(series_id, video_id)

    assert tools.overview.generated is False


def test_tools_return_none_for_a_missing_video(stored_video):
    workspace, series_id, _video_id = stored_video

    assert workspace.get_video_workspace_tools(series_id, "missing-video") is None
    assert workspace.get_video_workspace_tools("missing-series", "missing-video") is None


def test_tools_read_presence_in_one_statement(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    statements = []
    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)
    engine = mysql_sessions.kw["bind"]
    event.listen(engine, "before_cursor_execute", record)
    try:
        tools = workspace.get_video_workspace_tools(series_id, video_id)
    finally:
        event.remove(engine, "before_cursor_execute", record)

    selects = [item for item in statements if item.strip().upper().startswith("SELECT")]
    assert len(selects) == 1
    assert tools is not None and tools.overview.generated is False
