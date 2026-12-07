from __future__ import annotations

from pathlib import Path
from typing import Callable
import math

import httpx
from backend.core.concurrency import request_slot
from backend.core.metering import ResourceUsage, resource_budget_enabled, resource_call

from backend.video_summary.domain.models import Transcript, TranscriptSegment


class DeepgramTranscriptionError(RuntimeError):
    pass


class DeepgramTranscriber:
    def __init__(
        self,
        *,
        model: str,
        base_url: str,
        api_key: str,
        language: str = "auto",
        timeout_seconds: float = 600.0,
    ) -> None:
        self._model = model
        self._base_url = _normalize_base_url(base_url)
        self._api_key = api_key
        self._language = language
        self._timeout_seconds = timeout_seconds
        self.cache_identity = f"deepgram:{model}:{self._base_url}:{language}"

    def transcribe(
        self,
        audio_path: Path,
        output_stem: Path,
        progress: Callable[[float], None] | None = None,
    ) -> Transcript:
        if progress is not None:
            progress(0.0)
        if resource_budget_enabled():
            from backend.video_summary.infrastructure.media_tools import FfmpegMediaProcessor

            seconds = FfmpegMediaProcessor().probe_duration(audio_path)
            if not math.isfinite(seconds) or seconds <= 0:
                raise ValueError("ASR audio duration is unavailable.")
            seconds = math.ceil(seconds)
            with resource_call(ResourceUsage("asr", self._model, duration_seconds=seconds)) as measurement:
                transcript = self._transcribe_provider(audio_path, progress)
                measurement.complete(duration_seconds=seconds)
                return transcript
        return self._transcribe_provider(audio_path, progress)

    def _transcribe_provider(
        self,
        audio_path: Path,
        progress: Callable[[float], None] | None,
    ) -> Transcript:
        try:
            with request_slot("asr"):
                with Path(audio_path).open("rb") as audio_file, httpx.Client(timeout=self._timeout_seconds) as client:
                    response = client.post(
                        f"{self._base_url}/v1/listen",
                        params=self._request_params(),
                        headers={"Authorization": f"Token {self._api_key}"},
                        content=audio_file,
                    )
        except httpx.HTTPError as error:
            raise DeepgramTranscriptionError(f"Deepgram ASR 连接失败：{error}") from error

        if response.status_code in {401, 403}:
            raise DeepgramTranscriptionError("Deepgram API Key 无效或无权限，请检查后重试。")
        if response.status_code == 400:
            raise DeepgramTranscriptionError("Deepgram 拒绝了音频格式或请求参数，请检查音频文件。")
        if response.status_code != 200:
            raise DeepgramTranscriptionError(f"Deepgram ASR 转写失败：HTTP {response.status_code}")

        try:
            payload = response.json()
        except ValueError as error:
            raise DeepgramTranscriptionError("Deepgram ASR 返回了无效的 JSON。") from error

        segments, language = _map_response(payload, self._language)
        if progress is not None:
            progress(1.0)
        return Transcript(language=language, segments=segments)

    def _request_params(self) -> dict[str, str | bool]:
        params: dict[str, str | bool] = {
            "model": self._model,
            "smart_format": "true",
            "punctuate": "true",
            "utterances": "true",
        }
        if self._language == "auto":
            params["detect_language"] = "true"
        else:
            params["language"] = self._language
        return params


def _normalize_base_url(base_url: str) -> str:
    normalized = base_url.strip().rstrip("/")
    return normalized or "https://api.deepgram.com"


def _map_response(payload: dict[str, object], configured_language: str) -> tuple[list[TranscriptSegment], str]:
    results = payload.get("results")
    if not isinstance(results, dict):
        raise DeepgramTranscriptionError("Deepgram ASR 响应缺少 results 字段。")

    detected_language = configured_language
    response_language = results.get("detected_language")
    channels = results.get("channels")
    if (
        configured_language == "auto"
        and isinstance(channels, list)
        and channels
        and isinstance(channels[0], dict)
    ):
        response_language = channels[0].get("detected_language")
    if configured_language == "auto" and isinstance(response_language, str) and response_language.strip():
        detected_language = response_language.strip().lower()

    segments = _map_utterances(results.get("utterances"))
    if segments:
        return segments, detected_language

    segments = _map_channels(results.get("channels"))
    if segments:
        return segments, detected_language

    return [
        TranscriptSegment(
            start_seconds=0.0,
            end_seconds=0.0,
            text="无明显人声",
        )
    ], detected_language


def _map_utterances(value: object) -> list[TranscriptSegment]:
    if not isinstance(value, list):
        return []
    segments: list[TranscriptSegment] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        transcript = item.get("transcript")
        if not isinstance(transcript, str) or not transcript.strip():
            continue
        segments.append(
            TranscriptSegment(
                start_seconds=float(item.get("start", 0.0)),
                end_seconds=float(item.get("end", 0.0)),
                text=transcript,
            )
        )
    return segments


def _map_channels(value: object) -> list[TranscriptSegment]:
    if not isinstance(value, list) or not value:
        return []
    channel = value[0]
    if not isinstance(channel, dict):
        return []
    alternative = channel.get("alternatives")
    if not isinstance(alternative, list) or not alternative or not isinstance(alternative[0], dict):
        return []
    words = alternative[0].get("words")
    if isinstance(words, list) and words:
        return _map_words(words)
    transcript = alternative[0].get("transcript")
    if isinstance(transcript, str) and transcript.strip():
        return [
            TranscriptSegment(
                start_seconds=float(channel.get("start", 0.0) or 0.0),
                end_seconds=float(channel.get("end", 0.0) or 0.0),
                text=transcript,
            )
        ]
    return []


def _map_words(value: list[object]) -> list[TranscriptSegment]:
    words = [word for word in value if isinstance(word, dict) and isinstance(word.get("word"), str)]
    if not words:
        return []
    return [
        TranscriptSegment(
            start_seconds=float(word.get("start", 0.0)),
            end_seconds=float(word.get("end", 0.0)),
            text=word["word"],
        )
        for word in words
    ]
