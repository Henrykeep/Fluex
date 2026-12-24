"""转写命中扩展按视频缓存整份转写，同一视频的多个命中只读一次。"""

from llama_index.core.embeddings import MockEmbedding
from sqlalchemy import text

from backend.core.ids import new_ulid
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

    def __getattr__(self, name):
        return getattr(self._inner, name)

    def get_video_transcript(self, series_id, video_id):
        self.transcript_reads.append(video_id)
        return self._inner.get_video_transcript(series_id, video_id)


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
    # 基线：每次检索的系列签名健康检查本身会整读一次转写。
    service.search(**base_kwargs, expand_context=False)
    baseline_reads = list(counting.transcript_reads)

    counting.transcript_reads.clear()
    result = service.search(**base_kwargs, expand_context=True)
    expanded_reads = list(counting.transcript_reads)

    hits = [hit for hit in result["hits"] if hit["source_type"] == "transcript_chunk"]
    assert len(hits) >= 2
    assert all("best_match" in hit for hit in hits)
    # 命中扩展只应额外读一次转写（按视频去重），而不是按命中条数各读一次。
    assert len(expanded_reads) == len(baseline_reads) + 1
