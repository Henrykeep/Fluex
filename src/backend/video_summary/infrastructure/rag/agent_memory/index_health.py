"""Inspect published indexes without loading an embedding model or rebuilding data."""

from __future__ import annotations

import json
import logging

import lancedb

from backend.video_summary.infrastructure.rag.agent_memory.retrieval import (
    INDEX_TABLE_NAME,
    _build_video_signature,
    _escape_lance_string,
    _load_series_video_assets,
    _read_signature_file,
    _table_exists,
)


LOGGER = logging.getLogger(__name__)


def _indexed_video_ids_for_series(table, series_id: str) -> set[str]:
    """一次扫描取出该系列已有索引文档的视频 id，替代逐视频 count_rows。

    只投影 `metadata.video_id` 一列；过滤条件与旧逐视频探针的 series_id
    部分一致，成员判断等价于旧行为的 `count_rows > 0`。
    """
    where = f"metadata.series_id = '{_escape_lance_string(series_id)}'"
    rows = table.to_lance().to_table(filter=where, columns=["metadata.video_id"]).to_pylist()
    return {
        row["metadata.video_id"]
        for row in rows
        if isinstance(row.get("metadata.video_id"), str)
    }


def inspect_index_health(*, workspace, plan, embedding_profile, series_id: str | None = None):
    index_state = "missing"
    signatures = {}
    error = None
    profile_stale = False
    indexed_video_ids = set()
    series = None
    if series_id:
        series = workspace.get_series(series_id)
        if series is None:
            raise LookupError("series not found")
    try:
        if plan.generation:
            index_dir = workspace.cache_root / "rag-index" / plan.generation
            if index_dir.is_dir() and _table_exists(str(index_dir), INDEX_TABLE_NAME):
                stored = _read_signature_file(str(index_dir), INDEX_TABLE_NAME)
                profile_path = index_dir / "embedding-profile.json"
                if stored is not None and profile_path.is_file():
                    signatures = stored
                    profile = json.loads(profile_path.read_text(encoding="utf-8"))
                    profile_stale = profile != embedding_profile
                    index_state = "stale" if (
                        plan.revision > plan.completed_revision or profile_stale
                    ) else "ready"
                    # 系列内没有任何需要索引的视频时跳过扫描（旧路径此时执行 0 次
                    # count_rows，跳过扫描保持同样的零开销）。
                    if series is not None and any(video.processed or video.has_transcript for video in series.videos):
                        table = lancedb.connect(str(index_dir)).open_table(INDEX_TABLE_NAME)
                        indexed_video_ids = _indexed_video_ids_for_series(table, series.id)
    except (OSError, ValueError, KeyError, RuntimeError):
        LOGGER.exception("Published RAG index inspection failed")
        index_state = "failed"
        error = "检索索引无法读取，请重建索引。"

    video_states = {}
    if series is not None:
        # 每个系列固定条数 SELECT 取回全部视频制品，避免逐视频读取签名输入；
        # 只有确实需要比对新签名时才批量加载（索引缺失/失败或全部无需索引时不加载）。
        assets_by_video = None

        def _assets_for(video):
            nonlocal assets_by_video
            if assets_by_video is None:
                assets_by_video = _load_series_video_assets(workspace, series)
            return assets_by_video[video.id]

        for video in series.videos:
            if not video.processed and not video.has_transcript:
                video_states[video.id] = "not_required"
                continue
            if index_state in {"missing", "failed"}:
                video_states[video.id] = index_state
                continue
            stored = signatures.get(series_id, ())
            prefix = f"{series_id}:{video.id}:"
            if video.id not in indexed_video_ids or not any(value.startswith(prefix) for value in stored):
                video_states[video.id] = "missing"
            elif profile_stale or _build_video_signature(workspace, series, video, assets=_assets_for(video)) not in stored:
                video_states[video.id] = "stale"
            else:
                video_states[video.id] = "ready"
        if index_state == "ready" and any(value in {"missing", "stale"} for value in video_states.values()):
            index_state = "stale"
    return {"index_state": index_state, "video_states": video_states, "series_id": series_id,
        "requested_revision": plan.revision, "completed_revision": plan.completed_revision,
        "generation": plan.generation, "index_error": error}
