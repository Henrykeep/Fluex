"""Agent 上下文构建只用轻量总结，不重复加载章节转写。"""

from backend.agent_graph.runtime.nodes import _build_full_series_context_items, build_video_context_node
from backend.video_summary.library.models import (
    LibrarySeriesDTO,
    LibraryVideoCardDTO,
    TranscriptSegmentDTO,
    VideoSummaryDTO,
    VideoTranscriptDTO,
)


def _summary(series_id: str, video_id: str) -> VideoSummaryDTO:
    return VideoSummaryDTO(
        series_id=series_id,
        video_id=video_id,
        title="Video 1",
        summary={
            "one_sentence_summary": "一句话总结",
            "chapters": [{"title": "Intro", "summary": "Body", "start_seconds": 0, "end_seconds": 5}],
        },
    )


def _transcript(series_id: str, video_id: str) -> VideoTranscriptDTO:
    return VideoTranscriptDTO(
        series_id=series_id,
        video_id=video_id,
        title="Video 1",
        duration_seconds=10.0,
        segments=[TranscriptSegmentDTO(start_seconds=0.0, end_seconds=1.0, text="hello")],
    )


class _ForbiddenFullSummary:
    def get_video_summary(self, series_id: str, video_id: str):
        raise AssertionError("agent context must not load chapter transcript expansions")


class _VideoWorkspace(_ForbiddenFullSummary):
    def get_video_summary_context(self, series_id: str, video_id: str):
        return _summary(series_id, video_id)

    def get_video_transcript(self, series_id: str, video_id: str):
        return _transcript(series_id, video_id)


class _SeriesWorkspace(_ForbiddenFullSummary):
    def get_series(self, series_id: str):
        return LibrarySeriesDTO(
            id=series_id,
            title="Series 1",
            videos=[LibraryVideoCardDTO(id="video-1", title="Video 1", source_name="v.mp4", processed=True, status="ready")],
        )

    def get_video_summary_context(self, series_id: str, video_id: str):
        return _summary(series_id, video_id)

    def get_video_transcript(self, series_id: str, video_id: str):
        return _transcript(series_id, video_id)


def test_video_context_uses_light_summary_read():
    node = build_video_context_node(
        workspace=_VideoWorkspace(),
        retrieval_service=None,
        context_window_tokens=200_000,
        reserved_output_tokens=0,
    )
    state = {"series_id": "series-1", "video_id": "video-1", "user_message": "hi"}

    result = node(state)

    assert result["video_context_mode"] == "full_transcript"
    assert result["video_summary_included"] is True
    source_types = [item["source_type"] for item in result["retrieval_results"]]
    assert "summary_global" in source_types


def test_full_series_context_uses_light_summary_read():
    items = _build_full_series_context_items(
        workspace=_SeriesWorkspace(),
        state={"series_id": "series-1", "video_id": "", "user_message": "hi"},
        series_id="series-1",
    )

    source_types = [item["source_type"] for item in items]
    assert "summary_global" in source_types
    assert "transcript_full" in source_types


class _BatchSeriesWorkspace(_ForbiddenFullSummary):
    """提供系列批量总结/转写能力；逐视频读取必须不被调用。"""

    def __init__(self):
        self.batch_calls: list[tuple[str, list[str]]] = []

    def get_series(self, series_id: str):
        return LibrarySeriesDTO(
            id=series_id,
            title="Series 1",
            videos=[LibraryVideoCardDTO(id="video-1", title="Video 1", source_name="v.mp4", processed=True, status="ready")],
        )

    def get_series_summary_transcript(self, series_id: str, video_ids=None):
        self.batch_calls.append((series_id, video_ids))
        return {
            "video-1": {
                "summary": _summary(series_id, "video-1"),
                "transcript": _transcript(series_id, "video-1"),
            }
        }

    def get_video_summary_context(self, series_id: str, video_id: str):
        raise AssertionError("series batch reader must be preferred")

    def get_video_transcript(self, series_id: str, video_id: str):
        raise AssertionError("series batch reader must be preferred")


def test_full_series_context_prefers_the_series_batch_reader():
    workspace = _BatchSeriesWorkspace()
    state = {"series_id": "series-1", "video_id": "", "user_message": "hi"}

    items = _build_full_series_context_items(workspace=workspace, state=state, series_id="series-1")

    assert [item["source_type"] for item in items] == ["summary_global", "transcript_full"]
    assert items == _build_full_series_context_items(
        workspace=_SeriesWorkspace(), state=state, series_id="series-1")
    assert workspace.batch_calls == [("series-1", ["video-1"])]
