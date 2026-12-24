from __future__ import annotations

from collections.abc import Mapping

from backend.video_summary.generation.ports import ProgressReporter
from backend.video_summary.library.ports import SeriesMindmapGenerator, VideoLibraryReader


class GenerateSeriesMindmapFromLibrary:
    def __init__(self, workspace: VideoLibraryReader, generator: SeriesMindmapGenerator) -> None:
        self._workspace = workspace
        self._generator = generator

    async def run(
        self,
        series_id: str,
        progress_reporter: ProgressReporter | None = None,
        max_depth: int | None = None,
    ):
        series = self._workspace.get_series(series_id)
        if series is None or not series.videos:
            return None

        summaries = []
        # 导图提示词只消费 title / one_sentence_summary / 章节标题，因此读取
        # payload-only 的轻量总结；SQL 工作区按系列一次批量取回，其余实现逐视频。
        reader = getattr(self._workspace, "get_series_summary_contexts", None)
        batch = reader(series_id) if callable(reader) else None
        use_batch = isinstance(batch, Mapping)
        for video in series.videos:
            if use_batch and video.id in batch:
                summary = batch[video.id]
            else:
                summary = self._workspace.get_video_summary_context(series_id, video.id)
            if summary is not None:
                summaries.append({"title": summary.title, **summary.summary})

        if not summaries:
            return None

        catalog = self._workspace.get_series_catalog(series_id)

        try:
            await self._generator.run(
                series_id=series_id,
                series_title=series.title,
                catalog=catalog,
                video_summaries=summaries,
                progress_reporter=progress_reporter,
                max_depth=max_depth,
            )
        except LookupError:
            return None
        return self._workspace.get_series_mindmap(series_id)
