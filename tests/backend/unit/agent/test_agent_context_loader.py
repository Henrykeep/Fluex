"""Agent context loading must read only the requested series, not the whole library."""

from __future__ import annotations

from backend.video_summary.agent_adapter import WorkspaceAgentContextLoader
from backend.video_summary.library.models import LibrarySeriesDTO, WorkspaceDTO


class _SingleSeriesWorkspace:
    def __init__(self) -> None:
        self._series = LibrarySeriesDTO(id="series-1", title="Series 1", videos=[])

    def get_workspace(self) -> WorkspaceDTO:
        return WorkspaceDTO(id="workspace-1", title="Workspace")

    def get_series(self, series_id: str):
        return self._series if series_id == self._series.id else None

    def list_series(self):
        raise AssertionError("agent context loading must not scan the whole library")


def test_series_context_uses_the_single_series_lookup():
    context = WorkspaceAgentContextLoader(_SingleSeriesWorkspace()).load("series|series-1::conversation")

    assert context.series_id == "series-1"
    assert context.series_title == "Series 1"
