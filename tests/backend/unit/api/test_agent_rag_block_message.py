from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock

from backend.agent.memory.context import AgentContext
from backend.api.routes import agent as agent_module
from backend.api.routes.agent import _resolve_rag_block_message, _resolve_summary_block_message
from backend.video_summary.infrastructure.rag.rag_models import RAG_EMBEDDING_REQUIRED_MESSAGE
from backend.video_summary.library.models import LibrarySeriesDTO, LibraryVideoCardDTO


def test_agent_rag_gate_follows_the_current_embedding_provider(monkeypatch):
    settings = Mock()
    settings.agent_retrieval.embedding_provider = "fastembed"
    monkeypatch.setattr(agent_module, "load_settings", lambda *args: settings)
    container = Mock()
    container.rag_model_manager.has_active_download.return_value = False
    container.rag_model_manager.is_downloaded.return_value = False
    context = AgentContext(session_id="session", scope_type="series", series_id="series")

    assert _resolve_rag_block_message(context, container) == RAG_EMBEDDING_REQUIRED_MESSAGE

    settings.agent_retrieval.embedding_provider = "openai_compatible"

    assert _resolve_rag_block_message(context, container) is None


class _ForbiddenLibrary:
    def run(self):
        raise AssertionError("the series chat gate must not load the whole library")


def _series(processed: bool) -> LibrarySeriesDTO:
    return LibrarySeriesDTO(
        id="series-1",
        title="Series 1",
        videos=[
            LibraryVideoCardDTO(
                id="video-1", title="Video 1", source_name="video-1.mp4",
                processed=processed, status="ready" if processed else "pending",
            ),
        ],
    )


def test_series_chat_gate_reads_only_the_scoped_series():
    series = _series(processed=True)
    lookups: list[str] = []

    def get_series(series_id: str):
        lookups.append(series_id)
        return series if series_id == series.id else None

    container = SimpleNamespace(
        list_video_library=_ForbiddenLibrary(),
        linked_series_workspace=SimpleNamespace(get_series=get_series),
    )
    context = AgentContext(session_id="session", scope_type="series", series_id="series-1")

    assert _resolve_summary_block_message(context, container) is None
    assert lookups == ["series-1"]


def test_series_chat_gate_blocks_when_no_video_has_a_summary():
    series = _series(processed=False)
    container = SimpleNamespace(
        list_video_library=_ForbiddenLibrary(),
        linked_series_workspace=SimpleNamespace(get_series=lambda series_id: series),
    )
    context = AgentContext(session_id="session", scope_type="series", series_id="series-1")

    assert _resolve_summary_block_message(context, container) == "当前系列尚未生成 AI 概况，请先生成至少一个视频概况后再进行对话。"


def test_series_chat_gate_blocks_a_missing_series():
    container = SimpleNamespace(
        list_video_library=_ForbiddenLibrary(),
        linked_series_workspace=SimpleNamespace(get_series=lambda series_id: None),
    )
    context = AgentContext(session_id="session", scope_type="series", series_id="series-1")

    assert _resolve_summary_block_message(context, container) == "当前系列尚未生成 AI 概况，请先生成至少一个视频概况后再进行对话。"
