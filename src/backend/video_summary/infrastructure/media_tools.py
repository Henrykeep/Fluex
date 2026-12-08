"""基于 ffprobe / ffmpeg 的轻量媒体工具。

为 ASR 流程提供两件事：
- `probe_duration`：读出视频/音频的总时长（秒），用于转写进度比例；
- `extract_audio`：把任意媒体抽成 16kHz 单声道 WAV（whisper 推荐输入格式），
  并通过 `GenerationCancellationContext` 支持中途取消（终止 ffmpeg 子进程）。
"""

from __future__ import annotations

from functools import lru_cache
import json
import logging
import subprocess
from pathlib import Path
from threading import Lock
from uuid import uuid4

from backend.video_summary.generation.cancellation import GenerationCancellationContext, ProcessHandle
from backend.video_summary.generation.ports import NoTranscribableAudioError, NoVideoFramesError


LOGGER = logging.getLogger(__name__)
_DEFAULT_FRAME_EXTRACT_TIMEOUT_SECONDS = 30.0
_MP4_SUFFIXES = {".mp4", ".m4v", ".mov"}
# iOS Safari only decodes AV1 on devices with a hardware AV1 decoder (iPhone 15
# Pro and newer); HEVC in MP4 is equally unusable on many desktop browsers.
# H.264/AAC is the one combination every browser in use here can play.
_BROWSER_VIDEO_CODECS = frozenset({"h264"})
_BROWSER_AUDIO_CODECS = frozenset({"aac", "mp3"})


def _communicate_process(
    proc: subprocess.Popen[bytes],
    *,
    timeout_seconds: float | None = None,
    operation: str = "ffmpeg",
    video_path: Path | None = None,
) -> bytes:
    try:
        if timeout_seconds is None:
            _, stderr = proc.communicate()
        else:
            _, stderr = proc.communicate(timeout=timeout_seconds)
    except subprocess.TimeoutExpired as error:
        proc.kill()
        try:
            proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        target = f"：{video_path.name}" if video_path is not None else ""
        raise TimeoutError(f"ffmpeg {operation} 超时（>{timeout_seconds:g}s）{target}") from error
    return stderr or b""


class FfmpegMediaProcessor:
    """对 ffprobe / ffmpeg 命令行的薄封装，配合取消上下文一起使用。"""

    def probe_duration(self, video_path: Path) -> float:
        """调用 ffprobe 读取媒体时长。

        Args:
            video_path: 任意 ffprobe 可识别的媒体文件。

        Returns:
            总时长（秒，`float`）。

        Raises:
            subprocess.CalledProcessError: ffprobe 命令失败。
            ValueError: ffprobe 输出无法解析为浮点。
        """
        result = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(video_path),
            ],
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        return float(result.stdout.strip())

    def extract_audio(
        self,
        video_path: Path,
        audio_path: Path,
        cancellation: GenerationCancellationContext | None = None,
    ) -> Path:
        """把媒体抽成 16kHz 单声道 PCM s16le WAV（whisper 推荐输入）。

        关键行为：
        - 通过 `-y` 强制覆盖目标输出；
        - 关闭 stdout/stderr，避免子进程输出阻塞管道；
        - 若提供 `cancellation`，会注册 `ProcessHandle` 使取消时自动 `terminate`
          子进程；取消成功后即便 returncode 非 0 也不会抛 `CalledProcessError`。

        Args:
            video_path: 输入媒体路径。
            audio_path: 目标 WAV 路径，父目录会自动创建。
            cancellation: 可选的取消上下文；为 `None` 时同步等待 ffmpeg 完成。

        Returns:
            写入后的 `audio_path`。

        Raises:
            NoTranscribableAudioError: 输入媒体不含音频流。
            subprocess.CalledProcessError: ffmpeg 退出码非 0 且非取消导致时抛出。
        """
        audio_path.parent.mkdir(parents=True, exist_ok=True)
        if not self._has_audio_stream(video_path):
            raise NoTranscribableAudioError(f"媒体文件不含音频流：{video_path.name}")
        command = [
            "ffmpeg",
            "-v",
            "error",
            "-nostdin",
            "-y",
            "-i",
            str(video_path),
            "-vn",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-c:a",
            "pcm_s16le",
            str(audio_path),
        ]
        proc = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        stderr = b""
        if cancellation is not None:
            handle = ProcessHandle(_proc=proc)
            cancellation.register(handle)
            try:
                _, stderr = proc.communicate()
            finally:
                cancellation.unregister(handle)
        else:
            _, stderr = proc.communicate()

        if proc.returncode != 0 and not (cancellation is not None and cancellation.cancel_requested):
            _raise_ffmpeg_failure(
                operation="audio extraction",
                command=command,
                returncode=proc.returncode,
                stderr=stderr,
                video_path=video_path,
            )
        return audio_path

    def extract_frame(
        self,
        video_path: Path,
        timestamp_seconds: float,
        output_path: Path,
        cancellation: GenerationCancellationContext | None = None,
        timeout_seconds: float | None = _DEFAULT_FRAME_EXTRACT_TIMEOUT_SECONDS,
    ) -> Path:
        """用 ffmpeg 在指定时间点抽取 JPEG 图片。"""
        if timestamp_seconds < 0:
            raise ValueError("截图时间不能小于 0")
        if not _cached_has_video_stream(video_path):
            raise NoVideoFramesError(f"媒体不含可供截图的视频流：{video_path.name}")
        output_path.parent.mkdir(parents=True, exist_ok=True)
        command = [
            "ffmpeg",
            "-v",
            "error",
            "-nostdin",
            "-y",
            "-threads",
            "1",
            "-ss",
            f"{timestamp_seconds:.3f}",
            "-i",
            str(video_path),
            "-frames:v",
            "1",
            "-update",
            "1",
            "-q:v",
            "3",
            str(output_path),
        ]
        proc = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        stderr = b""
        if cancellation is not None:
            handle = ProcessHandle(_proc=proc)
            cancellation.register(handle)
            try:
                stderr = _communicate_process(
                    proc,
                    timeout_seconds=timeout_seconds,
                    operation="抽帧",
                    video_path=video_path,
                )
            finally:
                cancellation.unregister(handle)
        else:
            stderr = _communicate_process(
                proc,
                timeout_seconds=timeout_seconds,
                operation="抽帧",
                video_path=video_path,
            )
        if proc.returncode != 0 and not (cancellation is not None and cancellation.cancel_requested):
            _raise_ffmpeg_failure(
                operation="frame extraction",
                command=command,
                returncode=proc.returncode,
                stderr=stderr,
                video_path=video_path,
                timestamp_seconds=timestamp_seconds,
            )
        if cancellation is not None and cancellation.cancel_requested:
            raise InterruptedError("生成已取消")
        if not output_path.is_file():
            raise RuntimeError(f"ffmpeg 未生成截图：{output_path.name}")
        return output_path

    def ensure_browser_playable_mp4(self, video_path: Path) -> Path:
        """让 MP4 家族容器成为所有浏览器都能播放的副本。

        - 编解码器不受浏览器支持时（AV1/HEVC/其它音频），转码为 H.264 + AAC；
        - 仅索引位于媒体数据之后时，无损重封装并前置 ``moov``。

        非 MP4 家族容器不做处理（调用方只对可预览的 MP4 使用本方法）。
        """
        if self.needs_browser_playback_transcode(video_path):
            return self._transcode_for_browser(video_path)
        return self.ensure_mp4_fast_start(video_path)

    def ensure_mp4_fast_start(self, video_path: Path) -> Path:
        """将索引位于媒体数据之后的 MP4 无损重封装为可快速起播的文件。

        仅处理 MP4 家族容器；完整 ``moov`` 索引已经位于 ``mdat`` 前且不是
        碎片化 MP4 的文件直接返回，不重复读写。重封装成功后原子替换库内媒体
        副本，避免长期占用双份磁盘空间。
        """
        if not self.needs_browser_playback_optimization(video_path):
            return video_path

        temporary_path = video_path.with_name(
            f".{video_path.stem}.{uuid4().hex}.faststart{video_path.suffix}"
        )
        command = [
            "ffmpeg",
            "-v",
            "error",
            "-nostdin",
            "-y",
            "-i",
            str(video_path),
            "-map",
            "0",
            "-c",
            "copy",
            "-movflags",
            "+faststart",
            str(temporary_path),
        ]
        self._run_browser_preparation(command, video_path, temporary_path)
        return video_path

    def needs_browser_playback_optimization(self, video_path: Path) -> bool:
        """返回媒体是否需要无损重封装才能被浏览器快速起播。"""
        if video_path.suffix.lower() not in _MP4_SUFFIXES:
            return False
        return _is_browser_playable_mp4(video_path) is False

    def needs_browser_playback_transcode(self, video_path: Path) -> bool:
        """返回媒体是否使用了浏览器（尤其是 iOS Safari）无法解码的编码。

        只检查 MP4 家族容器；探测失败时按“无需转码”处理，让原有的快速
        起播逻辑继续工作，而不是因为一次 ffprobe 抖动阻断预览。
        """
        if video_path.suffix.lower() not in _MP4_SUFFIXES:
            return False
        video_codec, audio_codec = self._probe_stream_codecs(video_path)
        if video_codec is None:
            return False
        if video_codec not in _BROWSER_VIDEO_CODECS:
            return True
        return audio_codec is not None and audio_codec not in _BROWSER_AUDIO_CODECS

    def _probe_stream_codecs(self, video_path: Path) -> tuple[str | None, str | None]:
        try:
            stat = video_path.stat()
        except OSError:
            return _probe_codecs_for_version(str(video_path.resolve()), -1, -1)
        return _probe_codecs_for_version(str(video_path.resolve()), stat.st_mtime_ns, stat.st_size)

    def _transcode_for_browser(self, video_path: Path) -> Path:
        temporary_path = video_path.with_name(
            f".{video_path.stem}.{uuid4().hex}.browser{video_path.suffix}"
        )
        command = [
            "ffmpeg",
            "-v",
            "error",
            "-nostdin",
            "-y",
            "-i",
            str(video_path),
            "-map",
            "0:v:0",
            "-map",
            "0:a:0?",
            # yuv420p requires even dimensions; sources are usually even already.
            "-vf",
            "scale=trunc(iw/2)*2:trunc(ih/2)*2",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "23",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "160k",
            "-movflags",
            "+faststart",
            str(temporary_path),
        ]
        self._run_browser_preparation(command, video_path, temporary_path)
        return video_path

    def _run_browser_preparation(self, command: list[str], video_path: Path, temporary_path: Path) -> None:
        try:
            result = subprocess.run(
                command,
                check=False,
                capture_output=True,
            )
            if result.returncode != 0:
                _raise_ffmpeg_failure(
                    operation="browser playback preparation",
                    command=command,
                    returncode=result.returncode,
                    stderr=result.stderr,
                    video_path=video_path,
                )
            if not temporary_path.is_file():
                raise RuntimeError(f"ffmpeg 未生成浏览器播放文件：{temporary_path.name}")
            temporary_path.replace(video_path)
        finally:
            temporary_path.unlink(missing_ok=True)

    @staticmethod
    def _has_audio_stream(video_path: Path) -> bool:
        result = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "a:0",
                "-show_entries",
                "stream=index",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(video_path),
            ],
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        return bool(result.stdout.strip())

    @staticmethod
    def _has_video_stream(video_path: Path) -> bool:
        result = subprocess.run(
            [
                "ffprobe",
                "-v",
                "error",
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=index",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                str(video_path),
            ],
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        return bool(result.stdout.strip())


def _cached_has_video_stream(video_path: Path) -> bool:
    # A frame pool calls this once per frame (90 by default); probe each file version only once.
    try:
        stat = video_path.stat()
    except OSError:
        return FfmpegMediaProcessor._has_video_stream(video_path)
    return _has_video_stream_for_version(str(video_path.resolve()), stat.st_mtime_ns, stat.st_size)


@lru_cache(maxsize=256)
def _has_video_stream_for_version(path: str, _mtime_ns: int, _size: int) -> bool:
    return FfmpegMediaProcessor._has_video_stream(Path(path))


# Success-only cache: probing is deterministic per path+mtime+size, but a
# transient ffprobe failure must be retried on the next request instead of
# being remembered as "no codecs" for the lifetime of the process.
_CODEC_PROBE_CACHE: dict[tuple[str, int, int], tuple[str | None, str | None]] = {}
_CODEC_PROBE_CACHE_LOCK = Lock()
_CODEC_PROBE_CACHE_MAX = 256


def _probe_codecs_for_version(path: str, mtime_ns: int, size: int) -> tuple[str | None, str | None]:
    key = (path, mtime_ns, size)
    with _CODEC_PROBE_CACHE_LOCK:
        cached = _CODEC_PROBE_CACHE.get(key)
    if cached is not None:
        return cached
    result = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "stream=codec_type,codec_name",
            "-of",
            "json",
            path,
        ],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if result.returncode != 0:
        LOGGER.warning(
            "ffprobe failed while checking browser compatibility",
            extra={"event": "ffprobe_codec_check_failed", "video_path": path, "stderr": result.stderr},
        )
        return None, None
    try:
        streams = json.loads(result.stdout or "{}").get("streams", [])
    except (AttributeError, TypeError, ValueError):
        return None, None
    video_codec = next((stream.get("codec_name") for stream in streams if stream.get("codec_type") == "video"), None)
    audio_codec = next((stream.get("codec_name") for stream in streams if stream.get("codec_type") == "audio"), None)
    if video_codec is not None:
        with _CODEC_PROBE_CACHE_LOCK:
            if len(_CODEC_PROBE_CACHE) >= _CODEC_PROBE_CACHE_MAX:
                _CODEC_PROBE_CACHE.clear()
            _CODEC_PROBE_CACHE[key] = (video_codec, audio_codec)
    return video_codec, audio_codec


def _raise_ffmpeg_failure(
    *,
    operation: str,
    command: list[str],
    returncode: int,
    stderr: bytes,
    video_path: Path,
    timestamp_seconds: float | None = None,
) -> None:
    """记录 FFmpeg 原始失败证据后立即抛出原始 ``CalledProcessError``。"""
    error = subprocess.CalledProcessError(returncode, command, stderr=stderr)
    try:
        raise error
    except subprocess.CalledProcessError:
        LOGGER.exception(
            "ffmpeg %s failed",
            operation,
            extra={
                "event": "ffmpeg_failed",
                "command": command,
                "returncode": returncode,
                "stderr": stderr.decode("utf-8", errors="replace"),
                "video_path": video_path,
                "timestamp_seconds": timestamp_seconds,
            },
        )
        raise


def _is_browser_playable_mp4(video_path: Path) -> bool | None:
    """判断 MP4 是否有位于媒体数据前的完整索引；非 ISO BMFF 返回 ``None``。"""
    file_size = video_path.stat().st_size
    offset = 0
    has_front_moov = False
    with video_path.open("rb") as handle:
        while offset + 8 <= file_size:
            handle.seek(offset)
            header = handle.read(8)
            box_size = int.from_bytes(header[:4], "big")
            box_type = header[4:]
            header_size = 8
            if box_size == 1:
                extended_size = handle.read(8)
                if len(extended_size) != 8:
                    return None
                box_size = int.from_bytes(extended_size, "big")
                header_size = 16
            elif box_size == 0:
                box_size = file_size - offset
            if box_size < header_size or offset + box_size > file_size:
                return None
            if box_type == b"moof":
                return False
            if box_type == b"moov":
                has_front_moov = True
            if box_type == b"mdat":
                return has_front_moov
            offset += box_size
    return has_front_moov if has_front_moov else None
