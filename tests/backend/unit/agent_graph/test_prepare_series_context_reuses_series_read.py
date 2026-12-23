"""prepare_series_context 每个 graph run 只加载一次系列视频卡片。"""

from __future__ import annotations

from backend.agent_graph.runtime.nodes import build_prepare_series_context_node
from backend.video_summary.library.models import (
    LibrarySeriesDTO,
    LibraryVideoCardDTO,
    TranscriptSegmentDTO,
    VideoSummaryDTO,
    VideoTranscriptDTO,
)


class _CountingWorkspace:
    def __init__(self) -> None:
        self.get_series_calls = 0
        self._series = LibrarySeriesDTO(
            id="series-1",
            title="Series 1",
            videos=[LibraryVideoCardDTO(id="video-1", title="Video 1", source_name="v.mp4",
                                        processed=True, status="ready")],
        )

    def get_series(self, series_id: str):
        self.get_series_calls += 1
        return self._series if series_id == self._series.id else None

    def get_series_catalog(self, series_id: str):
        return {"series_id": series_id, "series_title": "Series 1", "videos": [{"video_id": "video-1"}]}

    def get_video_summary_context(self, series_id: str, video_id: str):
        return VideoSummaryDTO(
            series_id=series_id,
            video_id=video_id,
            title="Video 1",
            summary={"one_sentence_summary": "One line."},
        )

    def get_video_transcript(self, series_id: str, video_id: str):
        return VideoTranscriptDTO(
            series_id=series_id,
            video_id=video_id,
            title="Video 1",
            duration_seconds=2.0,
            segments=[TranscriptSegmentDTO(start_seconds=0.0, end_seconds=2.0, text="hello")],
        )


def test_prepare_series_context_reuses_the_validation_series_read():
    workspace = _CountingWorkspace()
    node = build_prepare_series_context_node(
        workspace=workspace,
        context_window_tokens=100_000,
        reserved_output_tokens=0,
    )

    next_state = node({"series_id": "series-1", "user_message": "hi"})

    assert workspace.get_series_calls == 1
    assert next_state["series_context_mode"] == "full_series"
    assert [item["source_type"] for item in next_state["retrieval_results"]] == [
        "summary_global",
        "transcript_full",
    ]


def test_prepare_series_context_keeps_the_empty_series_error():
    workspace = _CountingWorkspace()
    workspace._series = LibrarySeriesDTO(id="series-1", title="Series 1", videos=[])
    node = build_prepare_series_context_node(
        workspace=workspace,
        context_window_tokens=100_000,
        reserved_output_tokens=0,
    )

    try:
        node({"series_id": "series-1", "user_message": "hi"})
    except ValueError as error:
        assert str(error) == "此系列没有视频"
    else:  # pragma: no cover - 明确失败信息
        raise AssertionError("empty series must be rejected")
