from __future__ import annotations

import zipfile
from io import BytesIO

import pytest

from backend.video_summary.library.models import (
    KnowledgeCardDTO,
    LibrarySeriesDTO,
    LibraryVideoCardDTO,
    TranscriptSegmentDTO,
    VideoKnowledgeCardsDTO,
    VideoMindmapDTO,
    VideoSummaryDTO,
    VideoTranscriptDTO,
    VideoWorkspaceToolsDTO,
    WorkspaceToolDTO,
)
from backend.video_summary.library.usecases import ExportSeriesArchive


def test_exports_mixed_overviews_as_zip_and_skips_incomplete_videos() -> None:
    workspace = FakeWorkspace()
    use_case = ExportSeriesArchive(workspace)

    archive = use_case.run("series-1", "mixed")

    assert archive.filename == "课程-AI概括混合.zip"
    entries = _read_zip(archive.content)
    assert list(entries) == ["01-第一讲-AI概括混合.md"]
    assert "# 第一讲" in entries["01-第一讲-AI概括混合.md"]
    assert "核心问题" in entries["01-第一讲-AI概括混合.md"]
    assert "查看本章原文" in entries["01-第一讲-AI概括混合.md"]


def test_exports_knowledge_cards_as_zip() -> None:
    workspace = FakeWorkspace()
    use_case = ExportSeriesArchive(workspace)

    archive = use_case.run("series-1", "knowledge-cards")

    entries = _read_zip(archive.content)
    assert list(entries) == ["01-第一讲-知识卡片.md"]
    assert "# 第一讲 知识卡片" in entries["01-第一讲-知识卡片.md"]
    assert "## 冷启动" in entries["01-第一讲-知识卡片.md"]


def test_exports_mindmaps_as_zip() -> None:
    workspace = FakeWorkspace()
    use_case = ExportSeriesArchive(workspace)

    archive = use_case.run("series-1", "mindmaps")

    entries = _read_zip(archive.content)
    assert list(entries) == ["01-第一讲-思维导图.md"]
    assert "- **根节点**" in entries["01-第一讲-思维导图.md"]


def test_raises_when_no_exportable_artifacts_exist() -> None:
    workspace = FakeWorkspace()
    workspace.summaries.clear()
    workspace.transcripts.clear()
    use_case = ExportSeriesArchive(workspace)

    with pytest.raises(LookupError, match="no exportable mixed artifacts"):
        use_case.run("series-1", "mixed")


def test_reports_a_missing_series_without_scanning_the_workspace() -> None:
    workspace = FakeWorkspace()
    use_case = ExportSeriesArchive(workspace)

    with pytest.raises(LookupError, match="series not found 'missing'"):
        use_case.run("missing", "mixed")


def test_rejects_unknown_export_kind() -> None:
    workspace = FakeWorkspace()
    use_case = ExportSeriesArchive(workspace)

    with pytest.raises(ValueError, match="unsupported series export kind"):
        use_case.run("series-1", "bad")


def _read_zip(content: bytes) -> dict[str, str]:
    with zipfile.ZipFile(BytesIO(content)) as archive:
        return {
            name: archive.read(name).decode("utf-8")
            for name in archive.namelist()
        }


class FakeWorkspace:
    def __init__(self) -> None:
        self.series = LibrarySeriesDTO(
            id="series-1",
            title="课程",
            videos=[
                LibraryVideoCardDTO(
                    id="video-1",
                    title="第一讲",
                    source_name="video-1.mp4",
                    processed=True,
                    status="ready",
                ),
                LibraryVideoCardDTO(
                    id="video-2",
                    title="第二讲",
                    source_name="video-2.mp4",
                    processed=False,
                    status="pending",
                ),
            ],
        )
        self.summaries = {
            "video-1": VideoSummaryDTO(
                series_id="series-1",
                video_id="video-1",
                title="第一讲",
                summary={
                    "title": "第一讲",
                    "core_problem": "核心问题",
                    "key_takeaways": ["要点一"],
                    "chapters": [
                        {
                            "title": "开场",
                            "start_seconds": 0.0,
                            "end_seconds": 3.0,
                            "summary": "介绍主题",
                            "key_points": ["背景"],
                        }
                    ],
                },
            )
        }
        self.transcripts = {
            "video-1": VideoTranscriptDTO(
                series_id="series-1",
                video_id="video-1",
                title="第一讲",
                duration_seconds=3.0,
                segments=[
                    TranscriptSegmentDTO(start_seconds=0.0, end_seconds=3.0, text="开场介绍"),
                ],
            )
        }
        self.knowledge_cards = {
            "video-1": VideoKnowledgeCardsDTO(
                series_id="series-1",
                video_id="video-1",
                title="第一讲",
                cards=[
                    KnowledgeCardDTO(
                        id="card-1",
                        title="冷启动",
                        kind="method",
                        summary="先解决曝光。",
                        details="围绕目标用户发布内容。",
                        tags=["增长"],
                        keywords=["曝光"],
                        related_card_ids=[],
                    )
                ],
            )
        }
        self.mindmaps = {
            "video-1": VideoMindmapDTO(
                series_id="series-1",
                video_id="video-1",
                title="第一讲",
                mindmap={"title": "根节点", "summary": "概要", "children": []},
            )
        }

    def get_series(self, series_id: str) -> LibrarySeriesDTO | None:
        return self.series if self.series.id == series_id else None

    def list_series(self) -> list[LibrarySeriesDTO]:
        raise AssertionError("single-series lookups must not scan the workspace")

    def get_video_summary(self, series_id: str, video_id: str) -> VideoSummaryDTO | None:
        return self.summaries.get(video_id)

    def get_video_summary_context(self, series_id: str, video_id: str) -> VideoSummaryDTO | None:
        return self.summaries.get(video_id)

    def has_video_summary(self, series_id: str, video_id: str) -> bool:
        return video_id in self.summaries

    def has_video_transcript(self, series_id: str, video_id: str) -> bool:
        return video_id in self.transcripts

    def get_video_transcript(self, series_id: str, video_id: str) -> VideoTranscriptDTO | None:
        return self.transcripts.get(video_id)

    def get_video_knowledge_cards(self, series_id: str, video_id: str) -> VideoKnowledgeCardsDTO | None:
        return self.knowledge_cards.get(video_id)

    def get_video_mindmap(self, series_id: str, video_id: str) -> VideoMindmapDTO | None:
        return self.mindmaps.get(video_id)

    def get_video_workspace_tools(self, series_id: str, video_id: str) -> VideoWorkspaceToolsDTO | None:
        if video_id not in {card.id for card in self.series.videos}:
            return None
        cards = self.knowledge_cards.get(video_id)
        tool = lambda name, generated: WorkspaceToolDTO(
            id=name, title=name, available=True, generated=generated,
            status="ready" if generated else "pending")
        return VideoWorkspaceToolsDTO(
            series_id=series_id,
            video_id=video_id,
            overview=tool("overview", video_id in self.summaries),
            knowledge_cards=tool("knowledge-cards", bool(cards and cards.cards)),
            mindmap=tool("mindmap", video_id in self.mindmaps),
            notes=tool("notes", False),
            preview=tool("preview", False),
            ai_todo="",
        )


class _LightMixedWorkspace(FakeWorkspace):
    """Mixed export must use existence checks and the raw summary payload only."""

    def get_video_summary(self, series_id: str, video_id: str):
        raise AssertionError("mixed export must not load chapter transcripts")


class _BatchPresenceWorkspace(FakeWorkspace):
    """可用性判断必须走系列批量存在性探针，而不是逐视频读取。"""

    def get_series_artifact_presence(self, series_id: str) -> dict[str, dict[str, bool]]:
        presence: dict[str, dict[str, bool]] = {}
        for video in self.series.videos:
            transcript = self.transcripts.get(video.id)
            cards = self.knowledge_cards.get(video.id)
            presence[video.id] = {
                "has_summary": video.id in self.summaries,
                "has_cards": bool(cards and cards.cards),
                "has_mindmap": video.id in self.mindmaps,
                "has_transcript": transcript is not None,
                "has_transcript_segments": bool(transcript and transcript.segments),
            }
        return presence

    def get_video_workspace_tools(self, series_id: str, video_id: str) -> VideoWorkspaceToolsDTO | None:
        raise AssertionError("availability must use the series presence probe")

    def has_video_transcript(self, series_id: str, video_id: str) -> bool:
        raise AssertionError("availability must use the series presence probe")

    def get_video_transcript(self, series_id: str, video_id: str) -> VideoTranscriptDTO | None:
        raise AssertionError("availability must use the series presence probe")


def test_availability_prefers_the_series_presence_probe() -> None:
    batch = ExportSeriesArchive(_BatchPresenceWorkspace()).availability("series-1")
    fallback = ExportSeriesArchive(FakeWorkspace()).availability("series-1")

    assert [
        (item.kind, item.available, item.total, [missing.id for missing in item.missing])
        for item in batch
    ] == [
        (item.kind, item.available, item.total, [missing.id for missing in item.missing])
        for item in fallback
    ]
    assert [item.available for item in batch] == [1, 1, 1, 1]


class _BatchExportWorkspace(FakeWorkspace):
    """mixed/srt 导出必须走系列批量总结/转写读取。"""

    def __init__(self) -> None:
        super().__init__()
        self.batch_calls: list[tuple[str, list[str]]] = []

    def get_series_summary_transcript(self, series_id: str, video_ids=None):
        self.batch_calls.append((series_id, list(video_ids or [])))
        return {
            video_id: {
                "summary": self.summaries.get(video_id),
                "transcript": self.transcripts.get(video_id),
            }
            for video_id in (video_ids or [video.id for video in self.series.videos])
        }

    def get_video_summary_context(self, series_id: str, video_id: str) -> VideoSummaryDTO | None:
        raise AssertionError("mixed export must use the series batch reader")

    def get_video_transcript(self, series_id: str, video_id: str) -> VideoTranscriptDTO | None:
        raise AssertionError("mixed/srt export must use the series batch reader")


def test_mixed_and_srt_exports_prefer_the_series_batch_reader() -> None:
    batch_workspace = _BatchExportWorkspace()
    use_case = ExportSeriesArchive(batch_workspace)

    mixed = use_case.run("series-1", "mixed")
    srt = use_case.run("series-1", "srt")

    reference = ExportSeriesArchive(FakeWorkspace())
    assert _read_zip(mixed.content) == _read_zip(reference.run("series-1", "mixed").content)
    assert _read_zip(srt.content) == _read_zip(reference.run("series-1", "srt").content)
    assert batch_workspace.batch_calls == [
        ("series-1", ["video-1", "video-2"]),
        ("series-1", ["video-1", "video-2"]),
    ]


def test_export_batch_requests_only_the_selected_videos() -> None:
    workspace = _BatchExportWorkspace()

    archive = ExportSeriesArchive(workspace).run("series-1", "mixed", video_ids=["video-1"])

    assert workspace.batch_calls == [("series-1", ["video-1"])]
    assert list(_read_zip(archive.content)) == ["01-第一讲-AI概括混合.md"]


def test_mixed_export_uses_existence_checks_and_the_raw_summary_payload() -> None:
    workspace = _LightMixedWorkspace()
    use_case = ExportSeriesArchive(workspace)

    availability = use_case.availability("series-1")
    mixed = next(item for item in availability if item.kind == "mixed")
    assert (mixed.available, mixed.total) == (1, 2)
    assert [missing.id for missing in mixed.missing] == ["video-2"]

    archive = use_case.run("series-1", "mixed")
    assert "查看本章原文" in _read_zip(archive.content)["01-第一讲-AI概括混合.md"]


class _BatchKindExportWorkspace(FakeWorkspace):
    """knowledge-cards / mindmaps 导出必须走系列批量制品读取。"""

    def __init__(self) -> None:
        super().__init__()
        self.kind_batch_calls: list[tuple[str, str, list[str]]] = []

    def get_series_video_knowledge_cards(self, series_id: str, video_ids=None):
        ids = list(video_ids or [video.id for video in self.series.videos])
        self.kind_batch_calls.append(("knowledge-cards", series_id, ids))
        return {video_id: self.knowledge_cards.get(video_id) for video_id in ids}

    def get_series_video_mindmaps(self, series_id: str, video_ids=None):
        ids = list(video_ids or [video.id for video in self.series.videos])
        self.kind_batch_calls.append(("mindmaps", series_id, ids))
        return {video_id: self.mindmaps.get(video_id) for video_id in ids}

    def get_video_knowledge_cards(self, series_id: str, video_id: str) -> VideoKnowledgeCardsDTO | None:
        raise AssertionError("knowledge-cards export must use the series batch reader")

    def get_video_mindmap(self, series_id: str, video_id: str) -> VideoMindmapDTO | None:
        raise AssertionError("mindmaps export must use the series batch reader")


class _EmptyKindBatchWorkspace(FakeWorkspace):
    """批量结果缺席的视频必须逐视频回退，产物与纯逐视频路径一致。"""

    def get_series_video_knowledge_cards(self, series_id: str, video_ids=None):
        return {}

    def get_series_video_mindmaps(self, series_id: str, video_ids=None):
        return {}


def test_kind_exports_prefer_the_series_batch_reader() -> None:
    workspace = _BatchKindExportWorkspace()
    use_case = ExportSeriesArchive(workspace)

    cards = use_case.run("series-1", "knowledge-cards")
    mindmaps = use_case.run("series-1", "mindmaps")

    reference = ExportSeriesArchive(FakeWorkspace())
    assert _read_zip(cards.content) == _read_zip(reference.run("series-1", "knowledge-cards").content)
    assert _read_zip(mindmaps.content) == _read_zip(reference.run("series-1", "mindmaps").content)
    assert workspace.kind_batch_calls == [
        ("knowledge-cards", "series-1", ["video-1", "video-2"]),
        ("mindmaps", "series-1", ["video-1", "video-2"]),
    ]


def test_kind_exports_remember_the_selected_videos_for_the_batch_reader() -> None:
    workspace = _BatchKindExportWorkspace()

    cards = ExportSeriesArchive(workspace).run("series-1", "knowledge-cards", video_ids=["video-1"])

    assert workspace.kind_batch_calls == [("knowledge-cards", "series-1", ["video-1"])]
    assert list(_read_zip(cards.content)) == ["01-第一讲-知识卡片.md"]


def test_kind_exports_fall_back_per_video_when_the_batch_is_missing_entries() -> None:
    reference = ExportSeriesArchive(FakeWorkspace())

    cards = ExportSeriesArchive(_EmptyKindBatchWorkspace()).run("series-1", "knowledge-cards")
    mindmaps = ExportSeriesArchive(_EmptyKindBatchWorkspace()).run("series-1", "mindmaps")

    assert _read_zip(cards.content) == _read_zip(reference.run("series-1", "knowledge-cards").content)
    assert _read_zip(mindmaps.content) == _read_zip(reference.run("series-1", "mindmaps").content)
