"""Agent context loading must read only the requested series, not the whole library."""

from __future__ import annotations

from types import SimpleNamespace

from backend.video_summary.agent_adapter import WorkspaceAgentContextLoader
from backend.video_summary.library.models import WorkspaceDTO


class _SingleSeriesWorkspace:
    def get_workspace(self) -> WorkspaceDTO:
        return WorkspaceDTO(id="workspace-1", title="Workspace")

    def get_series_title(self, series_id: str):
        return "Series 1" if series_id == "series-1" else None

    def get_series(self, series_id: str):
        raise AssertionError("agent context loading must not load the full series projection")

    def list_series(self):
        raise AssertionError("agent context loading must not scan the whole library")


class _VideoScopeWorkspace(_SingleSeriesWorkspace):
    def get_video_workspace_tools(self, series_id, video_id):
        tool = SimpleNamespace(available=True, generated=False, status="pending")
        return SimpleNamespace(
            overview=tool, mindmap=tool, knowledge_cards=tool, notes=tool, preview=tool,
        )

    def get_video_chapter_titles(self, series_id, video_id):
        return ["Intro", "Deep dive"]

    def get_video_title(self, series_id, video_id):
        if (series_id, video_id) == ("series-1", "video-1"):
            return "Video 1"
        return "" if video_id == "empty-title-video" else None

    def get_video_summary(self, series_id, video_id):
        raise AssertionError("chapter titles must not hydrate the transcript segments")


def test_series_context_uses_the_series_title_lookup():
    context = WorkspaceAgentContextLoader(_SingleSeriesWorkspace()).load("series|series-1::conversation")

    assert context.series_id == "series-1"
    assert context.series_title == "Series 1"


def test_video_context_reads_chapter_titles_without_the_full_summary():
    context = WorkspaceAgentContextLoader(_VideoScopeWorkspace()).load("video|series-1|video-1::conversation")

    assert context.video_title == "Video 1"
    assert context.chapter_titles == ["Intro", "Deep dive"]


def test_video_context_falls_back_to_the_video_id_when_the_title_is_missing():
    context = WorkspaceAgentContextLoader(_VideoScopeWorkspace()).load("video|series-1|missing-video::conversation")

    assert context.video_id == "missing-video"
    assert context.video_title == "missing-video"


def test_video_context_keeps_an_empty_title_instead_of_the_id():
    context = WorkspaceAgentContextLoader(_VideoScopeWorkspace()).load("video|series-1|empty-title-video::conversation")

    assert context.video_id == "empty-title-video"
    assert context.video_title == ""
