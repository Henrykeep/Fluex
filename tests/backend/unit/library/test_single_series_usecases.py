import asyncio
from types import SimpleNamespace

import pytest

from backend.video_summary.library.models import LibrarySeriesDTO, LibraryVideoCardDTO, VideoMindmapDTO, VideoSummaryDTO
from backend.video_summary.library.usecases.series_mindmap_generation import GenerateSeriesMindmapFromLibrary
from backend.video_summary.library.usecases.series_synopsis_generation import build_series_catalog_payload
from backend.video_summary.library.usecases.study_plan import GenerateStudyPlan
from backend.video_summary.library.usecases.summary_generation import GenerateSeriesSummaryFromLibrary


class _SingleSeriesWorkspace:
    """Only answers `get_series`; any whole-workspace scan fails the test."""

    def __init__(self, series):
        self._series = series

    def get_series(self, series_id):
        if self._series is None or self._series.id != series_id:
            return None
        return self._series

    def list_series(self):
        raise AssertionError("single-series lookups must not scan the workspace")

    def get_video_summary(self, series_id, video_id):
        return None

    def get_video_summary_context(self, series_id, video_id):
        return None


def _series(videos=None):
    return LibrarySeriesDTO(
        id="series-1",
        title="Series 1",
        videos=videos
        if videos is not None
        else [
            LibraryVideoCardDTO(
                id="video-1",
                title="Video 1",
                source_name="video-1.mp4",
                processed=True,
                status="ready",
            ),
        ],
    )


def test_catalog_payload_reads_the_requested_series_directly():
    workspace = _SingleSeriesWorkspace(_series())

    payload = build_series_catalog_payload(workspace, "series-1")

    assert payload["series_id"] == "series-1"
    assert payload["series_title"] == "Series 1"
    assert [video["video_id"] for video in payload["videos"]] == ["video-1"]
    assert payload["videos"][0]["one_sentence_summary"] == ""


def test_catalog_payload_reports_a_missing_series_without_a_scan():
    workspace = _SingleSeriesWorkspace(None)

    with pytest.raises(LookupError, match="series not found 'missing'"):
        build_series_catalog_payload(workspace, "missing")


class _SummaryContextWorkspace(_SingleSeriesWorkspace):
    """Serves the light summary payload; the full summary read must not be used."""

    def get_video_summary(self, series_id, video_id):
        raise AssertionError("catalog payload must not load chapter transcripts")

    def get_video_summary_context(self, series_id, video_id):
        return VideoSummaryDTO(
            series_id=series_id,
            video_id=video_id,
            title="Summary Title",
            summary={
                "one_sentence_summary": "  One line.  ",
                "chapters": [{"title": " Intro "}, {"title": ""}, {"title": 123}, "not-a-chapter"],
            },
        )


def test_catalog_payload_uses_the_light_summary_read():
    workspace = _SummaryContextWorkspace(_series())

    payload = build_series_catalog_payload(workspace, "series-1")

    entry = payload["videos"][0]
    assert entry["title"] == "Summary Title"
    assert entry["one_sentence_summary"] == "One line."
    assert entry["chapter_titles"] == ["Intro", "123"]
    assert entry["processed"] is True


class _BatchSummaryContextWorkspace(_SummaryContextWorkspace):
    """提供系列批量总结读取；逐视频读取必须不被调用。"""

    def __init__(self, series):
        super().__init__(series)
        self.batch_calls: list[str] = []

    def get_series_summary_contexts(self, series_id):
        self.batch_calls.append(series_id)
        return {
            video.id: VideoSummaryDTO(
                series_id=series_id,
                video_id=video.id,
                title="Summary Title",
                summary={
                    "one_sentence_summary": "  One line.  ",
                    "chapters": [{"title": " Intro "}, {"title": ""}, {"title": 123}, "not-a-chapter"],
                },
            )
            for video in self._series.videos
        }

    def get_video_summary_context(self, series_id, video_id):
        raise AssertionError("series summary batch reader must be preferred")


class _PartialBatchSummaryWorkspace(_SummaryContextWorkspace):
    """批量结果缺少某个视频时，该视频退回逐视频读取。"""

    def __init__(self, series):
        super().__init__(series)
        self.single_calls: list[str] = []

    def get_series_summary_contexts(self, series_id):
        video = self._series.videos[0]
        return {
            video.id: VideoSummaryDTO(
                series_id=series_id,
                video_id=video.id,
                title="Batch Title",
                summary={"one_sentence_summary": "Batch line."},
            )
        }

    def get_video_summary_context(self, series_id, video_id):
        self.single_calls.append(video_id)
        return super().get_video_summary_context(series_id, video_id)


def test_catalog_payload_falls_back_for_videos_missing_from_the_batch():
    videos = [
        LibraryVideoCardDTO(id="video-1", title="Video 1", source_name="video-1.mp4", processed=True, status="ready"),
        LibraryVideoCardDTO(id="video-2", title="Video 2", source_name="video-2.mp4", processed=True, status="ready"),
    ]
    workspace = _PartialBatchSummaryWorkspace(_series(videos))

    payload = build_series_catalog_payload(workspace, "series-1")

    entries = {entry["video_id"]: entry for entry in payload["videos"]}
    assert workspace.single_calls == ["video-2"]
    assert entries["video-1"]["title"] == "Batch Title"
    assert entries["video-1"]["one_sentence_summary"] == "Batch line."
    assert entries["video-2"]["title"] == "Summary Title"
    assert entries["video-2"]["one_sentence_summary"] == "One line."


def test_catalog_payload_prefers_the_series_summary_batch_reader():
    workspace = _BatchSummaryContextWorkspace(_series())

    payload = build_series_catalog_payload(workspace, "series-1")

    reference = build_series_catalog_payload(_SummaryContextWorkspace(_series()), "series-1")
    assert payload["videos"] == reference["videos"]
    assert workspace.batch_calls == ["series-1"]


def test_series_mindmap_reads_the_requested_series_directly():
    workspace = _SingleSeriesWorkspace(_series())

    assert asyncio.run(GenerateSeriesMindmapFromLibrary(workspace, generator=None).run("series-1")) is None


def test_series_mindmap_reports_a_missing_series_without_a_scan():
    workspace = _SingleSeriesWorkspace(None)

    assert asyncio.run(GenerateSeriesMindmapFromLibrary(workspace, generator=None).run("missing")) is None


class _BatchMindmapSummaryWorkspace(_SingleSeriesWorkspace):
    """系列导图只消费 payload；批量总结必须优先，完整总结读取禁止。"""

    def __init__(self, series):
        super().__init__(series)
        self.batch_calls: list[str] = []

    def get_series_summary_contexts(self, series_id):
        self.batch_calls.append(series_id)
        return {
            video.id: VideoSummaryDTO(
                series_id=series_id,
                video_id=video.id,
                title="Summary Title",
                summary={"one_sentence_summary": "One line.", "chapters": [{"title": "Alpha"}]},
            )
            for video in self._series.videos
        }

    def get_video_summary(self, series_id, video_id):
        raise AssertionError("series mindmap must not load chapter transcripts")

    def get_video_summary_context(self, series_id, video_id):
        raise AssertionError("series summary batch reader must be preferred")

    def get_series_catalog(self, series_id):
        return {"series_id": series_id, "videos": []}

    def get_series_mindmap(self, series_id):
        return VideoMindmapDTO(
            series_id=series_id,
            video_id="",
            title="Root",
            mindmap={"title": "Root", "children": []},
        )


class _RecordingSeriesMindmapGenerator:
    def __init__(self):
        self.video_summaries = None

    async def run(self, *, series_id, series_title, catalog, video_summaries, progress_reporter=None, max_depth=None):
        self.video_summaries = video_summaries


def test_series_mindmap_prefers_the_series_summary_batch_reader():
    workspace = _BatchMindmapSummaryWorkspace(_series())
    generator = _RecordingSeriesMindmapGenerator()

    mindmap = asyncio.run(GenerateSeriesMindmapFromLibrary(workspace, generator).run("series-1"))

    assert workspace.batch_calls == ["series-1"]
    assert generator.video_summaries == [
        {"title": "Summary Title", "one_sentence_summary": "One line.", "chapters": [{"title": "Alpha"}]},
    ]
    assert mindmap is not None


class _PartialBatchMindmapWorkspace(_BatchMindmapSummaryWorkspace):
    """批量缺 key 的视频退回逐视频轻量读取。"""

    def get_series_summary_contexts(self, series_id):
        self.batch_calls.append(series_id)
        first = self._series.videos[0]
        return {
            first.id: VideoSummaryDTO(
                series_id=series_id,
                video_id=first.id,
                title="Batch Title",
                summary={"one_sentence_summary": "Batch line."},
            )
        }

    def get_video_summary_context(self, series_id, video_id):
        return VideoSummaryDTO(
            series_id=series_id,
            video_id=video_id,
            title="Fallback Title",
            summary={"one_sentence_summary": "Fallback line."},
        )


def test_series_mindmap_falls_back_for_videos_missing_from_the_batch():
    videos = [
        LibraryVideoCardDTO(id="video-1", title="Video 1", source_name="video-1.mp4", processed=True, status="ready"),
        LibraryVideoCardDTO(id="video-2", title="Video 2", source_name="video-2.mp4", processed=True, status="ready"),
    ]
    workspace = _PartialBatchMindmapWorkspace(_series(videos))
    generator = _RecordingSeriesMindmapGenerator()

    asyncio.run(GenerateSeriesMindmapFromLibrary(workspace, generator).run("series-1"))

    assert [(item["title"], item["one_sentence_summary"]) for item in generator.video_summaries] == [
        ("Batch Title", "Batch line."),
        ("Fallback Title", "Fallback line."),
    ]


def test_series_study_plan_reads_the_requested_series_directly():
    workspace = _SingleSeriesWorkspace(_series())

    assert asyncio.run(GenerateStudyPlan(workspace, generator=None).for_series("series-1", daily_minutes=30)) is None


def test_series_study_plan_reports_a_missing_series_without_a_scan():
    workspace = _SingleSeriesWorkspace(None)

    assert asyncio.run(GenerateStudyPlan(workspace, generator=None).for_series("missing", daily_minutes=30)) is None


class _ContextOnlyStudyPlanWorkspace(_SingleSeriesWorkspace):
    """学习计划只消费 payload 字段；附带章节转写的完整总结读取必须不被使用。"""

    def __init__(self, series):
        super().__init__(series)
        self.saved_plan = None

    def get_video_summary(self, series_id, video_id):
        raise AssertionError("study plan must not load chapter transcripts")

    def get_video_summary_context(self, series_id, video_id):
        return VideoSummaryDTO(
            series_id=series_id,
            video_id=video_id,
            title="Summary Title",
            summary={
                "one_sentence_summary": "One line.",
                "core_problem": "Why?",
                "chapters": [{"title": "Alpha", "summary": "First chapter.", "key_points": ["a"],
                              "start_seconds": 0, "end_seconds": 120}],
            },
        )

    def save_video_study_plan(self, series_id, video_id, *, plan):
        self.saved_plan = plan

    def get_video_study_plan(self, series_id, video_id):
        return self.saved_plan

    def save_series_study_plan(self, series_id, *, plan):
        self.saved_plan = plan

    def get_series_study_plan(self, series_id):
        return self.saved_plan


class _RecordingStudyPlanGenerator:
    def __init__(self):
        self.prompt_videos = None

    async def aplan(self, *, title, context, daily_minutes, videos):
        self.prompt_videos = videos
        return SimpleNamespace(sessions=[SimpleNamespace(
            chapters=[chapter["id"] for video in videos for chapter in video["chapters"]],
        )])

    async def acopy(self, **kwargs):
        raise AssertionError("a valid model split must not fall back")


def test_video_study_plan_uses_the_light_summary_read():
    workspace = _ContextOnlyStudyPlanWorkspace(_series())
    generator = _RecordingStudyPlanGenerator()

    plan = asyncio.run(GenerateStudyPlan(workspace, generator).for_video("series-1", "video-1", daily_minutes=30))

    assert plan["sessions"][0]["segments"][0]["chapter_title"] == "Alpha"
    assert generator.prompt_videos[0]["chapters"][0]["chapter"] == "Alpha"
    assert generator.prompt_videos[0]["chapters"][0]["summary"] == "First chapter."


def test_series_study_plan_uses_the_light_summary_read():
    workspace = _ContextOnlyStudyPlanWorkspace(_series())
    generator = _RecordingStudyPlanGenerator()

    plan = asyncio.run(GenerateStudyPlan(workspace, generator).for_series("series-1", daily_minutes=30))

    assert plan["sessions"][0]["segments"][0]["chapter_title"] == "Alpha"


class _BatchStudyPlanWorkspace(_ContextOnlyStudyPlanWorkspace):
    """系列学习计划必须走批量轻量总结读取。"""

    def __init__(self, series):
        super().__init__(series)
        self.batch_calls: list[str] = []

    def get_series_summary_contexts(self, series_id):
        self.batch_calls.append(series_id)
        return {
            video.id: VideoSummaryDTO(
                series_id=series_id,
                video_id=video.id,
                title="Summary Title",
                summary={
                    "one_sentence_summary": "One line.",
                    "chapters": [{"title": "Alpha", "summary": "First chapter.", "key_points": ["a"],
                                  "start_seconds": 0, "end_seconds": 120}],
                },
            )
            for video in self._series.videos
        }

    def get_video_summary_context(self, series_id, video_id):
        raise AssertionError("series study plan must use the series batch reader")


def test_series_study_plan_prefers_the_series_summary_batch_reader():
    workspace = _BatchStudyPlanWorkspace(_series())
    generator = _RecordingStudyPlanGenerator()

    plan = asyncio.run(GenerateStudyPlan(workspace, generator).for_series("series-1", daily_minutes=30))

    assert workspace.batch_calls == ["series-1"]
    assert plan["sessions"][0]["segments"][0]["chapter_title"] == "Alpha"


class _PartialBatchStudyPlanWorkspace(_BatchStudyPlanWorkspace):
    """批量缺 key 的视频退回逐视频轻量读取。"""

    def get_series_summary_contexts(self, series_id):
        self.batch_calls.append(series_id)
        first = self._series.videos[0]
        return {
            first.id: VideoSummaryDTO(
                series_id=series_id,
                video_id=first.id,
                title="Batch Title",
                summary={"chapters": [{"title": "Alpha", "start_seconds": 0, "end_seconds": 120}]},
            )
        }

    def get_video_summary_context(self, series_id, video_id):
        return VideoSummaryDTO(
            series_id=series_id,
            video_id=video_id,
            title="Fallback Title",
            summary={"chapters": [{"title": "Beta", "start_seconds": 0, "end_seconds": 120}]},
        )


def test_series_study_plan_falls_back_for_videos_missing_from_the_batch():
    videos = [
        LibraryVideoCardDTO(id="video-1", title="Video 1", source_name="video-1.mp4", processed=True, status="ready"),
        LibraryVideoCardDTO(id="video-2", title="Video 2", source_name="video-2.mp4", processed=True, status="ready"),
    ]
    workspace = _PartialBatchStudyPlanWorkspace(_series(videos))
    generator = _RecordingStudyPlanGenerator()

    asyncio.run(GenerateStudyPlan(workspace, generator).for_series("series-1", daily_minutes=30))

    assert [video["video"] for video in generator.prompt_videos] == ["Batch Title", "Fallback Title"]


def test_series_study_plan_skips_reads_for_an_empty_series():
    workspace = _BatchStudyPlanWorkspace(_series(videos=[]))
    generator = _RecordingStudyPlanGenerator()

    assert asyncio.run(GenerateStudyPlan(workspace, generator).for_series("series-1", daily_minutes=30)) is None
    assert workspace.batch_calls == []


def test_series_summary_generation_reads_the_requested_series_directly():
    workspace = _SingleSeriesWorkspace(_series())
    use_case = GenerateSeriesSummaryFromLibrary(workspace, generator=None, progress_tracker=None)

    assert use_case._get_series("series-1").title == "Series 1"

    with pytest.raises(LookupError, match="series not found 'missing'"):
        use_case._get_series("missing")
