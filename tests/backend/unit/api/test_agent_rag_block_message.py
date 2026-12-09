from __future__ import annotations

from unittest.mock import Mock

from backend.agent.memory.context import AgentContext
from backend.api.routes import agent as agent_module
from backend.api.routes.agent import _resolve_rag_block_message
from backend.video_summary.infrastructure.rag.rag_models import RAG_EMBEDDING_REQUIRED_MESSAGE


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
