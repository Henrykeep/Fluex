from types import SimpleNamespace

from llama_index.core.embeddings import MockEmbedding

from backend.video_summary.infrastructure.rag.agent_memory.retrieval import (
    INDEX_TABLE_NAME,
    SeriesRetrievalService,
    _build_documents,
    _build_series_signatures,
    _build_signatures_and_documents,
    _read_signature_file,
)
from backend.video_summary.library.models import VideoNoteDTO, VideoNotesDTO

ARTIFACT_READS = (
    "summary",
    "transcript",
    "notes",
    "knowledge_cards",
    "visual_evidence",
    "ai_summary",
    "ai_summary_visual_evidence",
)


class _TrackingWorkspace:
    """Serves one series with real note artifacts and records every artifact read."""

    def __init__(self, series):
        self._series = series
        self.reads: list[tuple[str, str]] = []
        self.note_contents = {video.id: f"body {video.id}" for video in series.videos}

    def list_series(self):
        return [self._series]

    def get_series(self, series_id):
        return self._series if self._series.id == series_id else None

    def update_note(self, video_id, content):
        self.note_contents[video_id] = content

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


class _BatchWorkspace(_TrackingWorkspace):
    """提供 SQL 批量读取能力；单测断言逐视频读取器完全不被调用。"""

    def __init__(self, series):
        super().__init__(series)
        self.batch_calls: list[str] = []

    def get_series_video_assets(self, series_id):
        self.batch_calls.append(series_id)
        return {
            video.id: {
                "summary": None,
                "transcript": None,
                "notes": VideoNotesDTO(
                    series_id=series_id,
                    video_id=video.id,
                    title=f"Video {video.id}",
                    notes=[
                        VideoNoteDTO(
                            id=f"note-{video.id}",
                            title="Note",
                            content=self.note_contents[video.id],
                            source="manual",
                            created_at="",
                            updated_at="",
                        )
                    ],
                ),
                "knowledge_cards": None,
                "visual_evidence": None,
                "ai_summary": None,
                "ai_summary_visual_evidence": None,
            }
            for video in self._series.videos
        }


def _series():
    return SimpleNamespace(
        id="series-1",
        title="Series 1",
        videos=[
            SimpleNamespace(id="video-a", title="Video A", status="ready", processed=True),
            SimpleNamespace(id="video-b", title="Video B", status="ready", processed=True),
        ],
    )


def _assert_each_artifact_read_once(workspace):
    assert sorted(workspace.reads) == sorted(
        (name, video_id)
        for name in ARTIFACT_READS
        for video_id in ("video-a", "video-b")
    )


def test_signatures_and_documents_match_the_separate_builders():
    workspace = _TrackingWorkspace(_series())
    reference_workspace = _TrackingWorkspace(_series())

    signatures, documents = _build_signatures_and_documents(workspace)

    assert signatures == _build_series_signatures(reference_workspace)
    assert documents == _build_documents(reference_workspace)
    assert any(document.metadata["source_type"] == "note" for document in documents)
    _assert_each_artifact_read_once(workspace)


def test_signatures_and_documents_prefer_the_series_batch_reader():
    workspace = _BatchWorkspace(_series())
    reference = _TrackingWorkspace(_series())

    signatures, documents = _build_signatures_and_documents(workspace)

    assert signatures == _build_series_signatures(reference)
    assert documents == _build_documents(reference)
    # 批量读取每个系列只调用一次，逐视频读取器全部绕过。
    assert workspace.batch_calls == ["series-1"]
    assert workspace.reads == []


def test_refresh_all_reads_each_artifact_once_per_video(tmp_path):
    workspace = _TrackingWorkspace(_series())
    service = SeriesRetrievalService(
        workspace=workspace,
        db_uri=str(tmp_path),
        embed_model=MockEmbedding(embed_dim=8),
    )

    service.refresh_all()

    _assert_each_artifact_read_once(workspace)
    assert _read_signature_file(str(tmp_path), INDEX_TABLE_NAME) == _build_series_signatures(
        _TrackingWorkspace(_series())
    )


def test_refresh_series_reads_each_artifact_once_and_stores_its_signature(tmp_path):
    workspace = _TrackingWorkspace(_series())
    service = SeriesRetrievalService(
        workspace=workspace,
        db_uri=str(tmp_path),
        embed_model=MockEmbedding(embed_dim=8),
    )

    service.refresh_series("series-1")
    _assert_each_artifact_read_once(workspace)

    workspace.reads.clear()
    service.refresh_series("series-1")
    _assert_each_artifact_read_once(workspace)
    assert _read_signature_file(str(tmp_path), INDEX_TABLE_NAME) == {
        "series-1": _build_series_signatures(_TrackingWorkspace(_series()))["series-1"]
    }


def test_incremental_series_refresh_reads_each_artifact_once(tmp_path):
    workspace = _TrackingWorkspace(_series())
    embed_model = MockEmbedding(embed_dim=8)
    source = tmp_path / "source"
    SeriesRetrievalService(workspace=workspace, db_uri=str(source), embed_model=embed_model).refresh_all()

    workspace.reads.clear()
    target = tmp_path / "target"
    SeriesRetrievalService(workspace=workspace, db_uri=str(target), embed_model=embed_model).refresh_incremental(
        source,
        [{"action": "refresh_series", "series_id": "series-1"}],
    )

    _assert_each_artifact_read_once(workspace)
    assert _read_signature_file(str(target), INDEX_TABLE_NAME) == _read_signature_file(
        str(source), INDEX_TABLE_NAME
    )


def test_incremental_video_upsert_reuses_the_signature_read_for_documents(tmp_path):
    workspace = _TrackingWorkspace(_series())
    embed_model = MockEmbedding(embed_dim=8)
    source = tmp_path / "source"
    SeriesRetrievalService(workspace=workspace, db_uri=str(source), embed_model=embed_model).refresh_all()

    workspace.update_note("video-a", "updated body")
    workspace.reads.clear()
    target = tmp_path / "target"
    SeriesRetrievalService(workspace=workspace, db_uri=str(target), embed_model=embed_model).refresh_incremental(
        source,
        [{"action": "upsert_video", "series_id": "series-1", "video_id": "video-a"}],
    )

    assert sorted(workspace.reads) == sorted((name, "video-a") for name in ARTIFACT_READS)
