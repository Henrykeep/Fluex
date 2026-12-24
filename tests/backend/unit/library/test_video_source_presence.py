"""GetVideoSource.run_series：优先批量探针，缺能力/非映射时逐视频回退。"""

from backend.video_summary.library.usecases import GetVideoSource


class _BatchWorkspace:
    def __init__(self, presence):
        self._presence = presence
        self.calls: list[tuple[str, list[str] | None]] = []

    def get_series_video_source_presence(self, series_id, video_ids=None):
        self.calls.append((series_id, video_ids))
        return self._presence

    def get_video_source(self, series_id, video_id):
        raise AssertionError("run_series must use the batch probe")


class _PerVideoWorkspace:
    def __init__(self, available):
        self._available = available
        self.calls: list[str] = []

    def get_video_source(self, series_id, video_id):
        self.calls.append(video_id)
        return object() if video_id in self._available else None


class _NonMappingBatchWorkspace(_PerVideoWorkspace):
    def get_series_video_source_presence(self, series_id, video_ids=None):
        return ["video-a"]


def test_run_series_prefers_the_batch_probe_and_defaults_missing_keys_to_unavailable() -> None:
    workspace = _BatchWorkspace({"video-a": True, "video-b": None})

    presence = GetVideoSource(workspace).run_series("series-1", ["video-a", "video-b", "video-c"])

    # 批量探针必须只收到传入的视频（None=全系列会让 blob 校验扩大到无关视频）。
    assert workspace.calls == [("series-1", ["video-a", "video-b", "video-c"])]
    # 批量结果缺席（并发删除）、值为 None 都按不可用处理。
    assert presence == {"video-a": True, "video-b": False, "video-c": False}


def test_run_series_falls_back_per_video_without_the_batch_capability() -> None:
    workspace = _PerVideoWorkspace({"video-a"})

    presence = GetVideoSource(workspace).run_series("series-1", ["video-a", "video-b"])

    assert workspace.calls == ["video-a", "video-b"]
    assert presence == {"video-a": True, "video-b": False}


def test_run_series_falls_back_when_the_batch_result_is_not_a_mapping() -> None:
    workspace = _NonMappingBatchWorkspace({"video-a"})

    presence = GetVideoSource(workspace).run_series("series-1", ["video-a", "video-b"])

    assert workspace.calls == ["video-a", "video-b"]
    assert presence == {"video-a": True, "video-b": False}


def test_run_series_skips_all_reads_for_an_empty_selection() -> None:
    workspace = _BatchWorkspace({"video-a": True})

    assert GetVideoSource(workspace).run_series("series-1", []) == {}
    assert workspace.calls == []
