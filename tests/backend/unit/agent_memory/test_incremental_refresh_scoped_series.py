from types import SimpleNamespace

from llama_index.core.embeddings import MockEmbedding
import pytest

from backend.video_summary.infrastructure.rag.agent_memory.retrieval import (
    INDEX_TABLE_NAME,
    SeriesRetrievalService,
    _read_signature_file,
)
from backend.video_summary.library.models import VideoNoteDTO, VideoNotesDTO


def _series(series_id: str, video_ids: list[str]):
    return SimpleNamespace(
        id=series_id,
        title=f"Series {series_id}",
        videos=[
            SimpleNamespace(id=video_id, title=f"Video {video_id}", status="ready", processed=True)
            for video_id in video_ids
        ],
    )


class _ScopedWorkspace:
    """Records series/artifact reads and can forbid whole-library scans."""

    def __init__(self, series_list):
        self._series_list = series_list
        self.reads: list[tuple[str, str]] = []
        self.get_series_calls: list[str] = []
        self.allow_list_series = True
        self.note_contents = {
            video.id: f"body {video.id}" for series in series_list for video in series.videos
        }

    def reset(self) -> None:
        self.reads.clear()
        self.get_series_calls.clear()

    def list_series(self):
        if not self.allow_list_series:
            raise AssertionError("incremental refresh must not load the whole library")
        return self._series_list

    def get_series(self, series_id):
        self.get_series_calls.append(series_id)
        return next((series for series in self._series_list if series.id == series_id), None)

    def get_video_summary(self, series_id, video_id):
        self.reads.append(("summary", video_id))
        return None

    def get_video_transcript(self, series_id, video_id):
        self.reads.append(("transcript", video_id))
        return None

    def get_video_notes(self, series_id, video_id):
        self.reads.append(("notes", video_id))
        return VideoNotesDTO(
            series_id=series_id,
            video_id=video_id,
            title=f"Video {video_id}",
            notes=[
                VideoNoteDTO(
                    id=f"note-{video_id}",
                    title="Note",
                    content=self.note_contents[video_id],
                    source="manual",
                    created_at="",
                    updated_at="",
                )
            ],
        )

    def get_video_knowledge_cards(self, series_id, video_id):
        self.reads.append(("knowledge_cards", video_id))
        return None

    def get_video_visual_evidence(self, series_id, video_id):
        self.reads.append(("visual_evidence", video_id))
        return None

    def get_video_ai_summary(self, series_id, video_id):
        self.reads.append(("ai_summary", video_id))
        return None

    def get_video_ai_summary_visual_evidence(self, series_id, video_id):
        self.reads.append(("ai_summary_visual_evidence", video_id))
        return None


def _workspace() -> _ScopedWorkspace:
    return _ScopedWorkspace([
        _series("series-1", ["video-a", "video-b"]),
        _series("series-2", ["video-c"]),
    ])


def _build_source(tmp_path, workspace):
    source = tmp_path / "source"
    SeriesRetrievalService(
        workspace=workspace,
        db_uri=str(source),
        embed_model=MockEmbedding(embed_dim=8),
    ).refresh_all()
    workspace.reset()
    workspace.allow_list_series = False
    return source


def _incremental(tmp_path, workspace, source, changes):
    target = tmp_path / "target"
    SeriesRetrievalService(
        workspace=workspace,
        db_uri=str(target),
        embed_model=MockEmbedding(embed_dim=8),
    ).refresh_incremental(source, changes)
    return target


def test_incremental_video_upserts_load_only_the_touched_series(tmp_path):
    workspace = _workspace()
    source = _build_source(tmp_path, workspace)

    target = _incremental(tmp_path, workspace, source, [
        {"action": "upsert_video", "series_id": "series-1", "video_id": "video-a"},
        {"action": "upsert_video", "series_id": "series-1", "video_id": "video-b"},
    ])

    assert workspace.get_series_calls == ["series-1"]
    assert {video_id for _, video_id in workspace.reads} == {"video-a", "video-b"}
    assert _read_signature_file(str(target), INDEX_TABLE_NAME) == _read_signature_file(
        str(source), INDEX_TABLE_NAME
    )


def test_incremental_series_refresh_loads_only_the_touched_series(tmp_path):
    workspace = _workspace()
    source = _build_source(tmp_path, workspace)

    target = _incremental(tmp_path, workspace, source, [
        {"action": "refresh_series", "series_id": "series-2"},
    ])

    assert workspace.get_series_calls == ["series-2"]
    assert {video_id for _, video_id in workspace.reads} == {"video-c"}
    assert _read_signature_file(str(target), INDEX_TABLE_NAME) == _read_signature_file(
        str(source), INDEX_TABLE_NAME
    )


def test_incremental_video_delete_needs_no_series_read(tmp_path):
    workspace = _workspace()
    source = _build_source(tmp_path, workspace)

    target = _incremental(tmp_path, workspace, source, [
        {"action": "delete_video", "series_id": "series-1", "video_id": "video-b"},
    ])

    assert workspace.get_series_calls == []
    assert workspace.reads == []
    signatures = _read_signature_file(str(target), INDEX_TABLE_NAME)
    assert any(part.startswith("series-1:video-a:") for part in signatures["series-1"])
    assert not any(part.startswith("series-1:video-b:") for part in signatures["series-1"])
    assert signatures["series-2"] == _read_signature_file(str(source), INDEX_TABLE_NAME)["series-2"]


def test_pre_cancelled_incremental_refresh_reads_nothing(tmp_path):
    workspace = _workspace()
    source = _build_source(tmp_path, workspace)

    def cancelled():
        raise RuntimeError("cancelled before refresh")

    with pytest.raises(RuntimeError, match="cancelled before refresh"):
        SeriesRetrievalService(
            workspace=workspace,
            db_uri=str(tmp_path / "target"),
            embed_model=MockEmbedding(embed_dim=8),
        ).refresh_incremental(
            source,
            [
                {"action": "upsert_video", "series_id": "series-1", "video_id": "video-a"},
                {"action": "refresh_series", "series_id": "series-2"},
            ],
            check_cancelled=cancelled,
        )

    # 预取消任务不加载任何系列、不读取任何制品。
    assert workspace.get_series_calls == []
    assert workspace.reads == []
