"""AI 概况引用帧落库：全部已存在的帧一次批量写入，而非逐帧事务。"""

from pathlib import Path

from backend.api.di.bootstrap import _materialize_ai_summary_frames
from backend.video_summary.generation.ports import NoVideoFramesError


class _FakeFrameExtractor:
    def probe_duration(self, video_path: Path) -> float:
        return 10.0

    def extract_frame(self, video_path: Path, timestamp_seconds: float, output_path: Path) -> Path:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(b"jpg")
        return output_path


class _FailingFrameExtractor(_FakeFrameExtractor):
    def extract_frame(self, video_path: Path, timestamp_seconds: float, output_path: Path) -> Path:
        if timestamp_seconds == 2.5:
            raise NoVideoFramesError("no video stream")
        return super().extract_frame(video_path, timestamp_seconds, output_path)


class _RecordingWorkspace:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, list[str]]] = []

    def save_binary_artifacts(self, *, video_id: str, kind: str, source_paths: list[Path]) -> None:
        self.calls.append((video_id, kind, [path.name for path in source_paths]))


def test_materialize_ai_summary_frames_saves_all_frames_in_one_batch(tmp_path: Path) -> None:
    workspace = _RecordingWorkspace()

    _materialize_ai_summary_frames(
        workspace, _FakeFrameExtractor(), video_id="video-1",
        video_path=tmp_path / "video.mp4", output_dir=tmp_path / "out",
        content="前言 [[IMG:1]] 中段 [[IMG:2.5]] 结尾")

    assert workspace.calls == [("video-1", "note_frame", ["1.jpg", "2.5.jpg"])]


def test_materialize_ai_summary_frames_skips_missing_and_out_of_range_frames(tmp_path: Path) -> None:
    workspace = _RecordingWorkspace()

    # 超过时长：materialize_note_frames 不落文件，批量只提交已存在的帧。
    _materialize_ai_summary_frames(
        workspace, _FakeFrameExtractor(), video_id="video-1",
        video_path=tmp_path / "video.mp4", output_dir=tmp_path / "out",
        content="超出时长 [[IMG:99]]")
    assert workspace.calls == []

    # 第二帧抽取失败：只提交第一帧，不为缺失文件构造路径。
    _materialize_ai_summary_frames(
        workspace, _FailingFrameExtractor(), video_id="video-1",
        video_path=tmp_path / "video.mp4", output_dir=tmp_path / "out",
        content="第一帧 [[IMG:1]] 第二帧 [[IMG:2.5]]")
    assert workspace.calls == [("video-1", "note_frame", ["1.jpg"])]
