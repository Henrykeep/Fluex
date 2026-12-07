from pathlib import Path

import httpx
import pytest

from backend.video_summary.infrastructure.asr.deepgram_transcriber import DeepgramTranscriber


class FakeClient:
    response = None

    def __init__(self, timeout):
        self.timeout = timeout

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def post(self, url, **kwargs):
        return self.response()


def _transcriber(language="auto"):
    return DeepgramTranscriber(
        model="nova-3",
        base_url="https://api.deepgram.com/",
        api_key="deepgram-key",
        language=language,
    )


def test_request_uses_stream_and_maps_utterances(monkeypatch, tmp_path):
    audio_path = tmp_path / "audio.wav"
    audio_path.write_bytes(b"audio-bytes")
    requests = []

    class Response:
        status_code = 200

        def json(self):
            return {
                "results": {
                    "detected_language": "zh",
                    "utterances": [
                        {"start": 0.25, "end": 2.5, "transcript": "你好"},
                        {"start": 2.5, "end": 4.0, "transcript": "世界"},
                    ],
                }
            }

    class Client:
        def __init__(self, timeout):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, **kwargs):
            requests.append((url, kwargs))
            return Response()

    monkeypatch.setattr("backend.video_summary.infrastructure.asr.deepgram_transcriber.httpx.Client", Client)
    progress = []
    transcript = _transcriber().transcribe(audio_path, tmp_path / "stem", progress.append)

    url, kwargs = requests[0]
    assert url == "https://api.deepgram.com/v1/listen"
    assert kwargs["headers"] == {"Authorization": "Token deepgram-key"}
    assert kwargs["params"] == {
        "model": "nova-3",
        "smart_format": "true",
        "punctuate": "true",
        "utterances": "true",
        "detect_language": "true",
    }
    assert isinstance(kwargs["content"], type(audio_path.open("rb")))
    assert transcript.language == "zh"
    assert [(segment.start_seconds, segment.end_seconds, segment.text) for segment in transcript.segments] == [
        (0.25, 2.5, "你好"),
        (2.5, 4.0, "世界"),
    ]
    assert progress[-1] == 1.0


def test_explicit_language_and_alternative_fallback(monkeypatch, tmp_path):
    audio_path = tmp_path / "audio.wav"
    audio_path.write_bytes(b"audio-bytes")
    requests = []

    class Response:
        status_code = 200

        def json(self):
            return {
                "results": {
                    "channels": [
                        {
                            "start": 0.1,
                            "end": 3.2,
                            "alternatives": [{"transcript": "fallback transcript", "words": []}],
                        }
                    ]
                }
            }

    class Client:
        def __init__(self, timeout):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, **kwargs):
            requests.append((url, kwargs))
            return Response()

    monkeypatch.setattr("backend.video_summary.infrastructure.asr.deepgram_transcriber.httpx.Client", Client)
    transcript = _transcriber("zh").transcribe(audio_path, tmp_path / "stem")

    assert requests[0][1]["params"]["language"] == "zh"
    assert "detect_language" not in requests[0][1]["params"]
    assert transcript.language == "zh"
    assert transcript.segments[0].text == "fallback transcript"


def test_auto_language_reads_official_channel_shape(monkeypatch, tmp_path):
    audio_path = tmp_path / "audio.wav"
    audio_path.write_bytes(b"audio-bytes")

    class Response:
        status_code = 200

        def json(self):
            return {
                "results": {
                    "channels": [
                        {
                            "detected_language": "fr",
                            "alternatives": [{"transcript": "bonjour"}],
                        }
                    ],
                    "utterances": [{"start": 0.0, "end": 1.0, "transcript": "bonjour"}],
                }
            }

    class Client:
        def __init__(self, timeout):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, **kwargs):
            return Response()

    monkeypatch.setattr("backend.video_summary.infrastructure.asr.deepgram_transcriber.httpx.Client", Client)
    transcript = _transcriber().transcribe(audio_path, tmp_path / "stem")

    assert transcript.language == "fr"


def test_empty_response_keeps_placeholder(monkeypatch, tmp_path):
    audio_path = tmp_path / "audio.wav"
    audio_path.write_bytes(b"audio-bytes")

    class Response:
        status_code = 200

        def json(self):
            return {"results": {"utterances": [], "channels": [{"alternatives": [{"transcript": ""}]}]}}

    class Client:
        def __init__(self, timeout):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, **kwargs):
            return Response()

    monkeypatch.setattr("backend.video_summary.infrastructure.asr.deepgram_transcriber.httpx.Client", Client)
    transcript = _transcriber().transcribe(audio_path, tmp_path / "stem")

    assert transcript.segments[0].text == "无明显人声"


def test_budget_enabled_uses_resource_call_and_request_slot(monkeypatch, tmp_path):
    audio_path = tmp_path / "audio.wav"
    audio_path.write_bytes(b"audio-bytes")
    request_slots = []

    class Client:
        def __init__(self, timeout):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, **kwargs):
            return type(
                "Response",
                (),
                {
                    "status_code": 200,
                    "json": lambda self: {
                        "results": {"utterances": [{"start": 0.0, "end": 2.0, "transcript": "hello"}]}
                    },
                },
            )()

    class MediaProcessor:
        def probe_duration(self, path):
            return 12.5

    completed = []
    class Measurement:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def complete(self, **kwargs):
            completed.append(kwargs)

    measurement = Measurement()
    monkeypatch.setattr(
        "backend.video_summary.infrastructure.asr.deepgram_transcriber.resource_budget_enabled",
        lambda: True,
    )
    monkeypatch.setattr(
        "backend.video_summary.infrastructure.asr.deepgram_transcriber.request_slot",
        lambda name: _record_request_slot(name, request_slots),
    )
    monkeypatch.setattr(
        "backend.video_summary.infrastructure.asr.deepgram_transcriber.resource_call",
        lambda usage: measurement,
    )
    monkeypatch.setattr(
        "backend.video_summary.infrastructure.media_tools.FfmpegMediaProcessor",
        MediaProcessor,
    )
    monkeypatch.setattr(
        "backend.video_summary.infrastructure.asr.deepgram_transcriber.httpx.Client",
        Client,
    )

    transcript = _transcriber().transcribe(audio_path, tmp_path / "stem")

    assert request_slots == ["asr"]
    assert completed == [{"duration_seconds": 13}]
    assert transcript.segments[0].text == "hello"


def _record_request_slot(name, request_slots):
    request_slots.append(name)
    return _null_context()


def _null_context():
    import contextlib

    return contextlib.nullcontext()


def test_auth_and_network_errors_are_actionable(monkeypatch, tmp_path):
    audio_path = tmp_path / "audio.wav"
    audio_path.write_bytes(b"audio-bytes")

    class Response:
        status_code = 401

        def json(self):
            return {}

    class Client:
        def __init__(self, timeout):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def post(self, url, **kwargs):
            return Response()

    monkeypatch.setattr("backend.video_summary.infrastructure.asr.deepgram_transcriber.httpx.Client", Client)
    with pytest.raises(RuntimeError, match="API Key 无效"):
        _transcriber().transcribe(audio_path, tmp_path / "stem")

    def raise_error(self, *args, **kwargs):
        raise httpx.ConnectError("offline")

    monkeypatch.setattr(Client, "post", raise_error)
    with pytest.raises(RuntimeError, match="Deepgram ASR 连接失败"):
        _transcriber().transcribe(audio_path, tmp_path / "stem")
