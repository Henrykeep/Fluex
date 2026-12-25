"""Series-scoped agent helpers must not scan the whole library."""

from __future__ import annotations

from backend.agent_graph.runtime.nodes import (
    _build_full_series_context_items,
    _resolve_series_title,
    build_understand_query_node,
)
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


class _TitleOnlyWorkspace:
    """Answers the dedicated title lookup; loading the whole series must fail."""

    def __init__(self, title: str | None = "Series 1") -> None:
        self._title = title

    def get_series_title(self, series_id: str):
        return self._title if series_id == "series-1" else None

    def get_series(self, series_id: str):
        raise AssertionError("title lookup must not load the series videos")

    def list_series(self):
        raise AssertionError("title lookup must not scan the whole library")


class _StoredCatalogWorkspace(_TitleOnlyWorkspace):
    """Only serves the stored series catalog, which already carries the title."""

    def get_series_title(self, series_id: str):
        raise AssertionError("understand_query must reuse the catalog title")

    def get_series_catalog(self, series_id: str):
        return {"series_id": series_id, "series_title": "Stored Series", "videos": []}


class _FakeUnderstanding:
    def model_dump(self, *, mode):
        return {"normalized_query": "q", "subqueries": [], "filters": {"series_id": "series-1"}}


class _RecordingProcessor:
    def __init__(self) -> None:
        self.series_titles: list[str] = []

    def run(self, *, user_message, series_id, series_title, series_catalog, memory_messages, debug_trace):
        self.series_titles.append(series_title)
        return _FakeUnderstanding()


def test_full_series_context_uses_the_single_series_lookup():
    items = _build_full_series_context_items(
        workspace=_SingleSeriesWorkspace(), state={"series_id": "series-1"}, series_id="series-1",
    )

    assert items == []


def test_series_title_lookup_uses_the_point_title_read():
    assert _resolve_series_title(workspace=_TitleOnlyWorkspace(), series_id="series-1") == "Series 1"


def test_series_title_lookup_returns_empty_for_unknown_series():
    assert _resolve_series_title(workspace=_TitleOnlyWorkspace(title=None), series_id="series-1") == ""


def test_understand_query_prefers_the_catalog_title():
    processor = _RecordingProcessor()
    node = build_understand_query_node(series_query_processor=processor, workspace=_TitleOnlyWorkspace())

    node({"series_id": "series-1", "user_message": "hi", "series_catalog": {"series_title": "Catalog Series"}})

    assert processor.series_titles == ["Catalog Series"]


def test_understand_query_reuses_the_stored_catalog_title():
    processor = _RecordingProcessor()
    node = build_understand_query_node(series_query_processor=processor, workspace=_StoredCatalogWorkspace())

    node({"series_id": "series-1", "user_message": "hi"})

    assert processor.series_titles == ["Stored Series"]


def test_understand_query_falls_back_to_the_point_title_read():
    processor = _RecordingProcessor()
    node = build_understand_query_node(series_query_processor=processor, workspace=_TitleOnlyWorkspace())

    node({"series_id": "series-1", "user_message": "hi", "series_catalog": {"series_title": ""}})

    assert processor.series_titles == ["Series 1"]
