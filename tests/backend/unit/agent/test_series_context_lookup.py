"""Series-scoped agent helpers must not scan the whole library."""

from __future__ import annotations

from backend.agent_graph.runtime.nodes import _build_full_series_context_items, _resolve_series_title
from backend.video_summary.library.models import LibrarySeriesDTO, LibraryVideoCardDTO


class _SingleSeriesWorkspace:
    def __init__(self) -> None:
        self._series = LibrarySeriesDTO(
            id="series-1",
            title="Series 1",
            videos=[LibraryVideoCardDTO(id="video-1", title="Video 1", source_name="v.mp4",
                                        processed=False, status="pending")],
        )

    def get_series(self, series_id: str):
        return self._series if series_id == self._series.id else None

    def list_series(self):
        raise AssertionError("series-scoped agent helpers must not scan the whole library")


def test_full_series_context_uses_the_single_series_lookup():
    items = _build_full_series_context_items(
        workspace=_SingleSeriesWorkspace(), state={"series_id": "series-1"}, series_id="series-1",
    )

    assert items == []


def test_series_title_lookup_uses_the_single_series_lookup():
    assert _resolve_series_title(workspace=_SingleSeriesWorkspace(), series_id="series-1") == "Series 1"
