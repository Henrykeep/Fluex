"""Agent metadata reads must not contend with active video playback."""

from unittest.mock import Mock

import pytest
from sqlalchemy import text

from backend.video_summary.agent_adapter import WorkspaceAgentContextLoader
from backend.video_summary.infrastructure.persistence.models import Summary


def test_agent_context_uses_sql_metadata_without_materializing_media(stored_video, tmp_path, monkeypatch):
    workspace, _, _ = stored_video
    source = tmp_path / "context-video.mp4"
    source.write_bytes(b"media content")
    series = workspace.import_local_series_from_paths(title="Context series", source_paths=[source])
    video = series.videos[0]
    materialize = Mock(side_effect=PermissionError("Media is currently playing"))
    monkeypatch.setattr(workspace._blobs, "materialize", materialize)

    context = WorkspaceAgentContextLoader(workspace).load(f"video|{series.id}|{video.id}::conversation")

    assert context.video_id == video.id
    assert context.video_title == video.title
    assert context.series_title == "Context series"
    assert context.preview.available
    assert context.chapter_titles == []
    materialize.assert_not_called()


def test_agent_context_reads_chapter_titles_from_the_summary_payload(stored_video, mysql_sessions, monkeypatch):
    workspace, series_id, video_id = stored_video
    with mysql_sessions.begin() as session:
        session.add(Summary(
            video_id=video_id, content_version=1, title="Video", markdown="# Video",
            payload={"chapters": [{"title": " Intro "}, {"title": ""}, {"title": 123}, "not-a-chapter"]},
            content_format_version=1,
        ))
    summary_reader = Mock()
    series_reader = Mock()
    monkeypatch.setattr(workspace, "get_video_summary", summary_reader)
    monkeypatch.setattr(workspace, "get_series", series_reader)

    context = WorkspaceAgentContextLoader(workspace).load(f"video|{series_id}|{video_id}::conversation")

    summary_reader.assert_not_called()
    series_reader.assert_not_called()
    assert context.chapter_titles == ["Intro", "123"]


def test_agent_context_rejects_unpublished_and_deleted_series(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video

    with mysql_sessions.begin() as session:
        session.execute(text("UPDATE series SET import_published=0 WHERE id=:series"), {"series": series_id})
    with pytest.raises(RuntimeError):
        WorkspaceAgentContextLoader(workspace).load(f"video|{series_id}|{video_id}::conversation")

    with mysql_sessions.begin() as session:
        session.execute(text("UPDATE series SET import_published=1,deleted_at=NOW() WHERE id=:series"), {"series": series_id})
    with pytest.raises(RuntimeError):
        WorkspaceAgentContextLoader(workspace).load(f"video|{series_id}|{video_id}::conversation")


def test_agent_context_reports_no_chapters_for_a_non_list_payload(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    with mysql_sessions.begin() as session:
        session.add(Summary(
            video_id=video_id, content_version=1, title="Video", markdown="# Video",
            payload={"chapters": "not-a-list"}, content_format_version=1,
        ))

    context = WorkspaceAgentContextLoader(workspace).load(f"video|{series_id}|{video_id}::conversation")

    assert context.chapter_titles == []
