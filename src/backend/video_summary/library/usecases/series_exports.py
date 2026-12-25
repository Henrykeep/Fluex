"""系列级制品批量导出用例。"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from io import BytesIO
from zipfile import ZIP_DEFLATED, ZipFile

from backend.video_summary.library.export_filenames import (
    clean_filename_stem,
    unique_filename,
    video_media_stem,
    video_title_stem,
)
from backend.video_summary.generation.renderers import render_markdown
from backend.video_summary.library.markdown_exports import (
    render_knowledge_cards_markdown,
    render_mixed_overview_markdown,
    render_notes_markdown,
    render_transcript_markdown,
)
from backend.video_summary.library.models import (
    KnowledgeCardDTO,
    LibrarySeriesDTO,
    LibraryVideoCardDTO,
    VideoKnowledgeCardsDTO,
    VideoNotesDTO,
    VideoSummaryDTO,
    VideoTranscriptDTO,
)
from backend.video_summary.library.ports import VideoLibraryReader
from backend.video_summary.library.subtitle_exports import render_srt


SERIES_EXPORT_KINDS = {"mixed", "knowledge-cards", "mindmaps", "srt"}
_KIND_LABELS = {
    "mixed": "AI概括混合",
    "knowledge-cards": "知识卡片",
    "mindmaps": "思维导图",
    "srt": "字幕",
}
_ENTRY_LABELS = {
    "mixed": "AI概括混合",
    "knowledge-cards": "知识卡片",
    "mindmaps": "思维导图",
}


@dataclass(frozen=True)
class SeriesExportMissingVideo:
    """某类导出里缺产物、会被跳过的视频。"""

    id: str
    title: str


@dataclass(frozen=True)
class SeriesExportKindAvailability:
    """一类系列导出在选定范围内的可导出情况。"""

    kind: str
    available: int
    total: int
    missing: list[SeriesExportMissingVideo]


@dataclass(frozen=True)
class SeriesExportArchive:
    """系列导出压缩包。"""

    filename: str
    content: bytes


class ExportSeriesArchive:
    """把系列下同类视频制品打包为 zip。"""

    def __init__(self, workspace: VideoLibraryReader) -> None:
        self._workspace = workspace

    def run(
        self,
        series_id: str,
        export_kind: str,
        video_ids: list[str] | None = None,
    ) -> SeriesExportArchive:
        if export_kind not in SERIES_EXPORT_KINDS:
            raise ValueError(f"unsupported series export kind '{export_kind}'")

        series = self._find_series(series_id)
        selected_ids = set(video_ids or [])
        assets = self._load_export_assets(series, export_kind, selected_ids)
        entries = self._build_entries(series, export_kind, selected_ids, assets)
        if not entries:
            raise LookupError(f"no exportable {export_kind} artifacts found for series '{series_id}'")

        series_stem = clean_filename_stem(series.title, fallback=clean_filename_stem(series.id))
        return SeriesExportArchive(
            filename=f"{series_stem}-{_KIND_LABELS[export_kind]}.zip",
            content=_zip_entries(entries),
        )

    def availability(
        self,
        series_id: str,
        video_ids: list[str] | None = None,
    ) -> list[SeriesExportKindAvailability]:
        """统计每类导出在选定范围内有几个视频能导出、缺哪些。

        判断方式与打包时相同，前端据此禁用按钮或提示会跳过的视频。
        """
        series = self._find_series(series_id)
        videos = _select_videos(series, set(video_ids or []))
        presence_reader = getattr(self._workspace, "get_series_artifact_presence", None)
        presence = presence_reader(series.id) if presence_reader is not None else None
        if isinstance(presence, Mapping):
            exportable = {
                video.id: self._exportable_kinds_from_presence(presence.get(video.id))
                for video in videos
            }
        else:
            exportable = {video.id: self._exportable_kinds(series.id, video.id) for video in videos}
        result: list[SeriesExportKindAvailability] = []
        for kind in ("mixed", "knowledge-cards", "mindmaps", "srt"):
            missing = [
                SeriesExportMissingVideo(id=video.id, title=video.title)
                for video in videos
                if kind not in exportable[video.id]
            ]
            result.append(SeriesExportKindAvailability(
                kind=kind,
                available=len(videos) - len(missing),
                total=len(videos),
                missing=missing,
            ))
        return result

    def _find_series(self, series_id: str) -> LibrarySeriesDTO:
        series = self._workspace.get_series(series_id)
        if series is None:
            raise LookupError(f"series not found '{series_id}'")
        return series

    def _build_entries(
        self,
        series: LibrarySeriesDTO,
        export_kind: str,
        selected_ids: set[str],
        assets: Mapping[str, dict[str, object]] | None = None,
    ) -> list[tuple[str, str]]:
        entries: list[tuple[str, str]] = []
        used: set[str] = set()
        for index, video in enumerate(series.videos, start=1):
            if selected_ids and video.id not in selected_ids:
                continue
            rendered = self._render_video_export(series.id, video.id, export_kind, assets)
            if rendered is None:
                continue
            entries.append((unique_filename(_entry_filename(index, video, export_kind), used), rendered))
        return entries

    def _load_export_assets(
        self,
        series: LibrarySeriesDTO,
        export_kind: str,
        selected_ids: set[str],
    ) -> Mapping[str, dict[str, object]] | None:
        """按导出类型整系列批量读取制品，缺批量能力时返回 None 逐视频读取。

        mixed/srt 一次读总结与转写（get_series + header + 分片共 3 条 SELECT）；
        knowledge-cards / mindmaps 各用一条系列 SELECT（连同 get_series 共 2 条），
        均与待导出视频数量无关。逐视频路径在 mixed 下每视频 2 条，其余三种
        类型每视频 1 条。
        """
        video_ids = [video.id for video in series.videos if not selected_ids or video.id in selected_ids]
        if not video_ids:
            return None
        if export_kind in {"mixed", "srt"}:
            reader = getattr(self._workspace, "get_series_summary_transcript", None)
            if not callable(reader):
                return None
            batch = reader(series.id, video_ids=video_ids)
            return batch if isinstance(batch, Mapping) else None
        if export_kind == "knowledge-cards":
            reader = getattr(self._workspace, "get_series_video_knowledge_cards", None)
            if not callable(reader):
                return None
            cards = reader(series.id, video_ids=video_ids)
            if not isinstance(cards, Mapping):
                return None
            return {video_id: {"knowledge_cards": item} for video_id, item in cards.items()}
        if export_kind == "mindmaps":
            reader = getattr(self._workspace, "get_series_video_mindmaps", None)
            if not callable(reader):
                return None
            mindmaps = reader(series.id, video_ids=video_ids)
            if not isinstance(mindmaps, Mapping):
                return None
            return {video_id: {"mindmap": item} for video_id, item in mindmaps.items()}
        return None

    @staticmethod
    def _exportable_kinds_from_presence(presence: dict[str, bool] | None) -> set[str]:
        """批量存在性标记 → 可导出类型，判断口径与逐视频工具探针一致。"""
        flags = presence or {}
        has_transcript = bool(flags.get("has_transcript"))
        kinds: set[str] = set()
        if flags.get("has_summary") and has_transcript:
            kinds.add("mixed")
        if flags.get("has_cards"):
            kinds.add("knowledge-cards")
        if flags.get("has_mindmap"):
            kinds.add("mindmaps")
        if has_transcript and flags.get("has_transcript_segments"):
            kinds.add("srt")
        return kinds

    def _exportable_kinds(self, series_id: str, video_id: str) -> set[str]:
        """用一次工具状态探针判断该视频可导出哪些类型，不再逐个加载制品。

        工具状态查询已包含总结/知识卡/思维导图的存在性；srt 额外要求至少
        一个转写分片，转写存在时再加载一次片段确认。
        """
        tools = self._workspace.get_video_workspace_tools(series_id, video_id)
        if tools is None:
            return set()
        kinds: set[str] = set()
        has_transcript = self._workspace.has_video_transcript(series_id, video_id)
        if tools.overview.generated and has_transcript:
            kinds.add("mixed")
        if tools.knowledge_cards.generated:
            kinds.add("knowledge-cards")
        if tools.mindmap.generated:
            kinds.add("mindmaps")
        if has_transcript:
            transcript = self._workspace.get_video_transcript(series_id, video_id)
            if transcript is not None and transcript.segments:
                kinds.add("srt")
        return kinds

    def _render_video_export(
        self,
        series_id: str,
        video_id: str,
        export_kind: str,
        assets: Mapping[str, dict[str, object]] | None = None,
    ) -> str | None:
        pair = assets.get(video_id) if isinstance(assets, Mapping) else None
        if export_kind == "srt":
            transcript = pair.get("transcript") if pair is not None else self._workspace.get_video_transcript(series_id, video_id)
            if transcript is None or not transcript.segments:
                return None
            return render_srt(transcript.segments)

        if export_kind == "mixed":
            if pair is not None:
                summary, transcript = pair.get("summary"), pair.get("transcript")
            else:
                summary = self._workspace.get_video_summary_context(series_id, video_id)
                transcript = self._workspace.get_video_transcript(series_id, video_id)
            if summary is None or transcript is None:
                return None
            return render_mixed_overview_markdown(summary.summary, _transcript_payload(transcript))

        if export_kind == "knowledge-cards":
            cards = (
                pair["knowledge_cards"] if pair is not None and "knowledge_cards" in pair
                else self._workspace.get_video_knowledge_cards(series_id, video_id)
            )
            if cards is None or not cards.cards:
                return None
            return render_knowledge_cards_markdown(_knowledge_cards_payload(cards))

        mindmap = (
            pair["mindmap"] if pair is not None and "mindmap" in pair
            else self._workspace.get_video_mindmap(series_id, video_id)
        )
        if mindmap is None:
            return None
        return _render_mindmap_markdown(mindmap.mindmap).strip() + "\n"


SERIES_EXPORT_MARKDOWN_KINDS = {"summary", "transcript", "mixed", "knowledge-cards", "notes"}


@dataclass(frozen=True)
class SeriesExportMarkdownItem:
    """单个视频的导出 Markdown，或与逐视频端点一致的缺失说明。"""

    video_id: str
    title: str
    status: str
    markdown: str | None = None
    error: str | None = None


class RenderSeriesExportMarkdown:
    """按系列批量读取并渲染每视频导出 Markdown，供 MCP 系列导出一次取回。

    每个视频的渲染结果与逐视频导出端点一致：summary 用 render_markdown，
    transcript 用 render_transcript_markdown，mixed 用
    render_mixed_overview_markdown，knowledge-cards 与 notes 用对应渲染器；
    缺失时的 error 文案也与逐视频端点的 404 detail 相同。读取优先走
    get_series_summary_contexts / get_series_summary_transcript /
    get_series_video_knowledge_cards / get_series_notes 的系列级批量查询，
    缺少批量能力时退回逐视频读取。
    """

    def __init__(self, workspace: VideoLibraryReader) -> None:
        self._workspace = workspace

    def run(
        self,
        series_id: str,
        export_kind: str,
        video_ids: list[str] | None = None,
    ) -> list[SeriesExportMarkdownItem]:
        if export_kind not in SERIES_EXPORT_MARKDOWN_KINDS:
            raise ValueError(f"unsupported markdown export kind '{export_kind}'")
        series = self._workspace.get_series(series_id)
        if series is None:
            raise LookupError(f"series not found '{series_id}'")
        videos = _select_videos(series, set(video_ids or []))
        selected = [video.id for video in videos]
        if export_kind == "summary":
            contexts = self._summary_contexts(series.id, selected)
            return [self._summary_item(series.id, video, contexts.get(video.id)) for video in videos]
        if export_kind in {"transcript", "mixed"}:
            pairs = self._summary_transcript(series.id, selected)
            return [self._mixed_item(series.id, video, export_kind, pairs.get(video.id)) for video in videos]
        if export_kind == "knowledge-cards":
            cards = self._knowledge_cards(series.id, selected)
            return [self._cards_item(series.id, video, cards.get(video.id)) for video in videos]
        notes = self._notes(series.id, selected)
        return [self._notes_item(series.id, video, notes.get(video.id)) for video in videos]

    def _summary_contexts(self, series_id: str, video_ids: list[str]) -> Mapping[str, VideoSummaryDTO | None]:
        reader = getattr(self._workspace, "get_series_summary_contexts", None)
        if callable(reader):
            contexts = reader(series_id)
            if isinstance(contexts, Mapping):
                return contexts
        return {
            video_id: self._workspace.get_video_summary_context(series_id, video_id)
            for video_id in video_ids
        }

    def _summary_transcript(self, series_id: str, video_ids: list[str]) -> Mapping[str, dict[str, object]]:
        reader = getattr(self._workspace, "get_series_summary_transcript", None)
        if callable(reader):
            batch = reader(series_id, video_ids=video_ids)
            if isinstance(batch, Mapping):
                return batch
        return {
            video_id: {
                "summary": self._workspace.get_video_summary_context(series_id, video_id),
                "transcript": self._workspace.get_video_transcript(series_id, video_id),
            }
            for video_id in video_ids
        }

    def _knowledge_cards(self, series_id: str, video_ids: list[str]) -> Mapping[str, VideoKnowledgeCardsDTO | None]:
        reader = getattr(self._workspace, "get_series_video_knowledge_cards", None)
        if callable(reader):
            cards = reader(series_id, video_ids=video_ids)
            if isinstance(cards, Mapping):
                return cards
        return {
            video_id: self._workspace.get_video_knowledge_cards(series_id, video_id)
            for video_id in video_ids
        }

    def _notes(self, series_id: str, video_ids: list[str]) -> Mapping[str, VideoNotesDTO | None]:
        reader = getattr(self._workspace, "get_series_notes", None)
        if callable(reader):
            entries = reader(series_id)
            if isinstance(entries, list):
                return {entry.video_id: entry for entry in entries}
        return {
            video_id: self._workspace.get_video_notes(series_id, video_id)
            for video_id in video_ids
        }

    @staticmethod
    def _exported(video: LibraryVideoCardDTO, markdown: str) -> SeriesExportMarkdownItem:
        return SeriesExportMarkdownItem(video_id=video.id, title=video.title, status="exported", markdown=markdown)

    @staticmethod
    def _missing(video: LibraryVideoCardDTO, detail: str) -> SeriesExportMarkdownItem:
        return SeriesExportMarkdownItem(video_id=video.id, title=video.title, status="missing", error=detail)

    def _summary_item(self, series_id: str, video: LibraryVideoCardDTO, summary: VideoSummaryDTO | None) -> SeriesExportMarkdownItem:
        if summary is None:
            # 与逐视频 summary.md 导出端点的 404 detail 保持一致。
            return self._missing(video, f"summary markdown not found for video '{series_id}/{video.id}'")
        return self._exported(video, render_markdown(summary.summary))

    def _mixed_item(self, series_id: str, video: LibraryVideoCardDTO, export_kind: str,
                    pair: dict[str, object] | None) -> SeriesExportMarkdownItem:
        transcript = pair.get("transcript") if pair is not None else None
        if export_kind == "transcript":
            # transcript.md 只要求转写存在，没有总结也能导出。
            if transcript is None:
                return self._missing(video, f"transcript not found for video '{series_id}/{video.id}'")
            return self._exported(video, render_transcript_markdown(_transcript_payload(transcript)))
        summary = pair.get("summary") if pair is not None else None
        if summary is None:
            return self._missing(video, f"summary not found for video '{series_id}/{video.id}'")
        if transcript is None:
            return self._missing(video, f"transcript not found for video '{series_id}/{video.id}'")
        return self._exported(video, render_mixed_overview_markdown(summary.summary, _transcript_payload(transcript)))

    def _cards_item(self, series_id: str, video: LibraryVideoCardDTO, cards: VideoKnowledgeCardsDTO | None) -> SeriesExportMarkdownItem:
        if cards is None or not cards.cards:
            return self._missing(video, f"knowledge cards not found for video '{series_id}/{video.id}'")
        return self._exported(video, render_knowledge_cards_markdown(_knowledge_cards_payload(cards)))

    def _notes_item(self, series_id: str, video: LibraryVideoCardDTO, notes: VideoNotesDTO | None) -> SeriesExportMarkdownItem:
        if notes is None or not notes.notes:
            return self._missing(video, f"notes not found for video '{series_id}/{video.id}'")
        return self._exported(video, render_notes_markdown(notes.title, {"notes": [note.__dict__ for note in notes.notes]}))


def _select_videos(series: LibrarySeriesDTO, selected_ids: set[str]) -> list[LibraryVideoCardDTO]:
    if not selected_ids:
        return list(series.videos)
    return [video for video in series.videos if video.id in selected_ids]


def _entry_filename(index: int, video: LibraryVideoCardDTO, export_kind: str) -> str:
    """压缩包内文件名。

    字幕不加序号、用原文件名，和视频放在同一目录时播放器能自动加载；
    Markdown 用「序号-标题-类型」，解压后按系列顺序排列。
    """
    if export_kind == "srt":
        return f"{video_media_stem(video.title, video.source_name, video.id, is_linked=video.is_linked)}.srt"
    return f"{index:02d}-{video_title_stem(video.title, video.id)}-{_ENTRY_LABELS[export_kind]}.md"


def _transcript_payload(transcript: VideoTranscriptDTO) -> dict[str, object]:
    return {
        "title": transcript.title,
        "duration_seconds": transcript.duration_seconds,
        "segments": [
            {
                "start_seconds": segment.start_seconds,
                "end_seconds": segment.end_seconds,
                "text": segment.text,
            }
            for segment in transcript.segments
        ],
    }


def _knowledge_cards_payload(cards: VideoKnowledgeCardsDTO) -> dict[str, object]:
    return {
        "title": cards.title,
        "cards": [_knowledge_card_payload(card) for card in cards.cards],
    }


def _knowledge_card_payload(card: KnowledgeCardDTO) -> dict[str, object]:
    return {
        "id": card.id,
        "title": card.title,
        "kind": card.kind,
        "summary": card.summary,
        "details": card.details,
        "tags": list(card.tags),
        "keywords": list(card.keywords),
        "related_card_ids": list(card.related_card_ids),
    }


def _zip_entries(entries: list[tuple[str, str]]) -> bytes:
    buffer = BytesIO()
    with ZipFile(buffer, "w", compression=ZIP_DEFLATED) as archive:
        for filename, content in entries:
            archive.writestr(filename, content.encode("utf-8"))
    return buffer.getvalue()


def _render_mindmap_markdown(node: dict[str, object], depth: int = 0) -> str:
    indent = "  " * depth
    title = str(node.get("title", ""))
    summary = str(node.get("summary", ""))
    lines = [f"{indent}- **{title}**"]
    if summary:
        lines.append(f"{indent}  {summary}")
    children = node.get("children", []) or []
    if isinstance(children, list):
        for child in children:
            if isinstance(child, dict):
                lines.append(_render_mindmap_markdown(child, depth + 1))
    return "\n".join(lines)
