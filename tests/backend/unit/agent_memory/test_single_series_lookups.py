from types import SimpleNamespace
from unittest.mock import patch

from backend.video_summary.infrastructure.rag.agent_memory.retrieval import (
    MetaStateReader,
    _build_documents,
    _build_documents_for_series,
    _build_series_signature,
    _build_series_signatures,
)


class _SingleSeriesWorkspace:
    """Only answers `get_series` (plus an empty asset batch); any whole-workspace scan fails the test."""

    def __init__(self, series):
        self._series = series

    def get_series(self, series_id):
        if self._series is None or self._series.id != series_id:
            return None
        return self._series

    def get_series_video_assets(self, series_id):
        return {}

    def list_series(self):
        raise AssertionError("single-series reads must not scan the workspace")


class _BatchWorkspace:
    """Answers `list_series`; per-series re-fetches during a batch pass fail the test."""

    def __init__(self, series):
        self._series = list(series)

    def list_series(self):
        return list(self._series)

    def get_series_video_assets(self, series_id):
        return {}

    def get_series(self, series_id):
        raise AssertionError("batch builders must reuse the listed series")


def _series():
    return SimpleNamespace(
        id="series-1",
        title="Series 1",
        videos=[SimpleNamespace(id="video-a"), SimpleNamespace(id="video-b")],
    )


def test_meta_state_reads_the_requested_series_directly():
    reader = MetaStateReader(workspace=_SingleSeriesWorkspace(_series()))

    assert reader.read(scope_type="series", series_id="series-1", video_id="") == {
        "scope_type": "series",
        "series_id": "series-1",
        "series_title": "Series 1",
        "video_count": 2,
    }


def test_meta_state_reports_a_missing_series_without_a_scan():
    reader = MetaStateReader(workspace=_SingleSeriesWorkspace(None))

    assert reader.read(scope_type="series", series_id="missing", video_id="") == {
        "scope_type": "series",
        "series_id": "missing",
        "error": "series_not_found",
    }


def test_series_signature_reads_the_requested_series_directly():
    workspace = _SingleSeriesWorkspace(_series())

    with patch(
        "backend.video_summary.infrastructure.rag.agent_memory.retrieval._build_video_signature",
        side_effect=lambda _workspace, series, video, **_: f"{series.id}:{video.id}",
    ):
        assert _build_series_signature(workspace, "series-1") == (
            "series-1:video-a",
            "series-1:video-b",
        )

    assert _build_series_signature(workspace, "missing") == ()


def test_series_documents_read_the_requested_series_directly():
    workspace = _SingleSeriesWorkspace(_series())

    with patch(
        "backend.video_summary.infrastructure.rag.agent_memory.retrieval._build_documents_for_video",
        side_effect=lambda _workspace, *, series_id, video_id: [f"{series_id}:{video_id}"],
    ) as build:
        assert _build_documents_for_series(workspace, series_id="series-1") == [
            "series-1:video-a",
            "series-1:video-b",
        ]
        assert build.call_count == 2

    assert _build_documents_for_series(workspace, series_id="missing") == []


def test_series_signatures_reuse_the_listed_series():
    workspace = _BatchWorkspace([_series()])

    with patch(
        "backend.video_summary.infrastructure.rag.agent_memory.retrieval._build_video_signature",
        side_effect=lambda _workspace, series, video, **_: f"{series.id}:{video.id}",
    ):
        assert _build_series_signatures(workspace) == {
            "series-1": ("series-1:video-a", "series-1:video-b"),
        }


def test_workspace_documents_reuse_the_listed_series():
    workspace = _BatchWorkspace([_series()])

    with patch(
        "backend.video_summary.infrastructure.rag.agent_memory.retrieval._build_documents_for_video",
        side_effect=lambda _workspace, *, series_id, video_id: [f"{series_id}:{video_id}"],
    ):
        assert _build_documents(workspace) == ["series-1:video-a", "series-1:video-b"]
