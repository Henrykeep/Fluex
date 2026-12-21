from types import SimpleNamespace

from backend.agent.memory.context import AgentContext
from backend.agent.schemas.tool_calls import ListSeriesVideosCall
from backend.video_summary.tools.library_info import create_list_series_videos_handler


class _SingleSeriesWorkspace:
    """Only answers `get_series`; any whole-workspace scan fails the test."""

    def __init__(self, series):
        self._series = series

    def get_series(self, series_id):
        if self._series is None or self._series.id != series_id:
            return None
        return self._series

    def list_series(self):
        raise AssertionError("single-series reads must not scan the workspace")


def _context(series_id: str) -> AgentContext:
    return AgentContext(
        session_id=f"series|{series_id}",
        workspace_title="Workspace",
        scope_type="series",
        series_id=series_id,
    )


def _series():
    return SimpleNamespace(
        id="series-1",
        title="Series 1",
        videos=[SimpleNamespace(id="video-a", title="A", processed=True, status="ready")],
    )


def test_list_series_videos_reads_the_series_directly():
    handler = create_list_series_videos_handler(_SingleSeriesWorkspace(_series()))

    result = handler(ListSeriesVideosCall(), _context("series-1"))

    assert result.status == "ok"
    assert result.payload == {
        "series_id": "series-1",
        "series_title": "Series 1",
        "videos": [{"video_id": "video-a", "title": "A", "processed": True, "status": "ready"}],
    }


def test_list_series_videos_reports_a_missing_series_without_a_scan():
    handler = create_list_series_videos_handler(_SingleSeriesWorkspace(None))

    result = handler(ListSeriesVideosCall(), _context("missing"))

    assert result.status == "not_found"
    assert result.payload == {"series_id": "missing", "videos": []}
