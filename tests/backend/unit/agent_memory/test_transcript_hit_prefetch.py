"""转写命中预取：单视频跳过批量、多视频去重并过滤坏映射。"""

from types import SimpleNamespace

from backend.video_summary.infrastructure.rag.agent_memory.retrieval import _prefetch_transcript_hits


def _node(*, video_id: object, source_type: str = "transcript_chunk"):
    return SimpleNamespace(
        node=SimpleNamespace(metadata={"video_id": video_id, "source_type": source_type})
    )


class _BatchWorkspace:
    def __init__(self, result):
        self._result = result
        self.calls: list[tuple[str, list[str]]] = []

    def get_series_summary_transcript(self, series_id, video_ids=None):
        self.calls.append((series_id, list(video_ids or [])))
        return self._result


class _NoBatchWorkspace:
    pass


def test_prefetch_skips_the_batch_for_a_single_video() -> None:
    workspace = _BatchWorkspace({"video-a": {"transcript": "A"}})

    result = _prefetch_transcript_hits(
        workspace,
        "series-1",
        [_node(video_id="video-a"), _node(video_id="video-a"), _node(video_id=None)],
    )

    # 单视频批量不省查询（header+分片 2 条 vs 逐视频 1 条），交给懒回退。
    assert result == {}
    assert workspace.calls == []


def test_prefetch_dedupes_videos_and_keeps_only_complete_pairs() -> None:
    workspace = _BatchWorkspace({
        "video-a": {"summary": "S", "transcript": "A"},
        "video-b": {"summary": "S"},
        "video-c": "not-a-mapping",
        "video-d": {"transcript": "D"},
    })

    result = _prefetch_transcript_hits(
        workspace,
        "series-1",
        [
            _node(video_id="video-a"),
            _node(video_id="video-b"),
            _node(video_id="video-a"),
            _node(video_id="video-c"),
            _node(video_id="video-d"),
            _node(video_id="video-e", source_type="summary_chunk"),
        ],
    )

    assert workspace.calls == [("series-1", ["video-a", "video-b", "video-c", "video-d"])]
    # 缺 transcript 键与 pair 非映射的视频由调用方逐视频回退。
    assert result == {"video-a": "A", "video-d": "D"}


def test_prefetch_falls_back_when_the_workspace_cannot_batch() -> None:
    result = _prefetch_transcript_hits(
        _NoBatchWorkspace(),
        "series-1",
        [_node(video_id="video-a"), _node(video_id="video-b")],
    )

    assert result == {}


def test_prefetch_falls_back_when_the_batch_result_is_not_a_mapping() -> None:
    workspace = _BatchWorkspace(["video-a", "video-b"])

    result = _prefetch_transcript_hits(
        workspace,
        "series-1",
        [_node(video_id="video-a"), _node(video_id="video-b")],
    )

    assert result == {}
