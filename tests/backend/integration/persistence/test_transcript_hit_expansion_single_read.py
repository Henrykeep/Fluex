"""转写命中扩展优先按系列批量读取整份转写，同一视频的多个命中只读一次。"""

from llama_index.core.embeddings import MockEmbedding
from sqlalchemy import text

from backend.core.ids import new_ulid
from backend.video_summary.infrastructure.persistence.control_plane_repository import SqlControlPlaneRepository
from backend.video_summary.infrastructure.rag.agent_memory.retrieval import SeriesRetrievalService


def _seed_transcript(mysql_sessions, *, video_id: str, count: int = 6) -> None:
    with mysql_sessions.begin() as session:
        session.execute(text("""INSERT INTO transcripts (video_id,content_version,language,source_type,duration_ms)
            VALUES (:video,1,'zh','faster_whisper',:duration)"""), {"video": video_id, "duration": count * 5000})
        for ordinal in range(count):
            session.execute(text("""INSERT INTO transcript_segments (id,video_id,content_version,ordinal,start_ms,end_ms,text)
                VALUES (:id,:video,1,:ordinal,:start,:end,:content)"""),
                {"id": new_ulid(), "video": video_id, "ordinal": ordinal,
                 "start": ordinal * 5000, "end": (ordinal + 1) * 5000,
                 "content": f"第{ordinal}段：这是一段关于视频剪辑技巧与渲染流程的讲解内容，涵盖素材整理、时间线、转场与导出设置的完整要点说明。"})


class _CountingWorkspace:
    """按视频记录转写读取次数，其余读取透传给真实工作区。"""

    def __init__(self, inner):
        self._inner = inner
        self.transcript_reads = []
        self.batch_reads = []

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def get_video_transcript(self, series_id, video_id):
        self.transcript_reads.append(video_id)
        return self._inner.get_video_transcript(series_id, video_id)

    def get_series_summary_transcript(self, series_id, video_ids=None):
        self.batch_reads.append((series_id, list(video_ids or [])))
        return self._inner.get_series_summary_transcript(series_id, video_ids=video_ids)


class _BatchRecordingWorkspace:
    """记录系列转写批量读取的入参，其余读取透传。"""

    def __init__(self, inner):
        self._inner = inner
        self.batch_reads: list[tuple[str, list[str]]] = []

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def get_series_summary_transcript(self, series_id, video_ids=None):
        self.batch_reads.append((series_id, list(video_ids or [])))
        return self._inner.get_series_summary_transcript(series_id, video_ids=video_ids)


class _PerVideoReader:
    """隐藏批量能力，让命中扩展退回逐视频读取。"""

    def __init__(self, inner):
        self._inner = inner

    def __getattr__(self, name):
        if name == "get_series_summary_transcript":
            raise AttributeError(name)
        return getattr(self._inner, name)


def test_transcript_hits_reuse_one_transcript_read_per_video(stored_video, mysql_sessions, tmp_path):
    workspace, series_id, video_id = stored_video
    _seed_transcript(mysql_sessions, video_id=video_id)
    counting = _CountingWorkspace(workspace)
    service = SeriesRetrievalService(
        workspace=counting,
        db_uri=str(tmp_path),
        embed_model=MockEmbedding(embed_dim=32),
    )
    service.refresh_all()
    base_kwargs = dict(
        scope_type="series",
        series_id=series_id,
        video_id="",
        query="视频剪辑技巧",
        target_source="transcript",
        context_window_seconds=1,
        max_hits=5,
    )
    # 预热一次，让索引健康检查等一次性读取落定。
    service.search(**base_kwargs, expand_context=False)
    counting.transcript_reads.clear()
    counting.batch_reads.clear()
    # 基线：不扩展时不读转写。
    service.search(**base_kwargs, expand_context=False)
    baseline_reads = list(counting.transcript_reads)
    assert counting.batch_reads == []

    counting.transcript_reads.clear()
    result = service.search(**base_kwargs, expand_context=True)
    expanded_reads = list(counting.transcript_reads)

    hits = [hit for hit in result["hits"] if hit["source_type"] == "transcript_chunk"]
    assert len(hits) >= 2
    assert all("best_match" in hit for hit in hits)
    # 命中只涉及一个视频：批量不省查询（2 条 vs 1 条），整轮按视频去重后
    # 只逐视频读一次转写，不调用系列批量读取。
    assert len(expanded_reads) == len(baseline_reads) + 1
    assert counting.batch_reads == []


def test_transcript_hits_expand_from_one_series_batch(stored_video, mysql_sessions, tmp_path):
    workspace, series_id, video_id = stored_video
    control = SqlControlPlaneRepository(mysql_sessions)
    second_id = control.create_video(series_id=series_id, title="Second", source_kind="local")
    _seed_transcript(mysql_sessions, video_id=video_id)
    _seed_transcript(mysql_sessions, video_id=second_id)
    recording = _BatchRecordingWorkspace(workspace)
    service = SeriesRetrievalService(
        workspace=recording,
        db_uri=str(tmp_path / "batch"),
        embed_model=MockEmbedding(embed_dim=32),
    )
    service.refresh_all()
    recording.batch_reads.clear()
    kwargs = dict(
        scope_type="series",
        series_id=series_id,
        video_id="",
        query="视频剪辑技巧",
        target_source="transcript",
        context_window_seconds=1,
        max_hits=10,
    )
    result = service.search(**kwargs, expand_context=True)

    # 两个视频的命中合并为一次批量读取，入参为去重后的视频 id。
    assert len(recording.batch_reads) == 1
    assert set(recording.batch_reads[0][1]) == {video_id, second_id}
    hits = [hit for hit in result["hits"] if hit["source_type"] == "transcript_chunk"]
    assert {hit["video_id"] for hit in hits} == {video_id, second_id}

    reference_service = SeriesRetrievalService(
        workspace=_PerVideoReader(workspace),
        db_uri=str(tmp_path / "per-video"),
        embed_model=MockEmbedding(embed_dim=32),
    )
    reference_service.refresh_all()
    reference = reference_service.search(**kwargs, expand_context=True)
    assert result["hits"] == reference["hits"]
