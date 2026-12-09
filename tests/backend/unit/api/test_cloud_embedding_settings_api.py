from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock
import sys

from fastapi.testclient import TestClient

from backend.core.context import WorkspaceContext
from backend.local.http.app import create_app
from backend.local.routes.settings import list_rag_models, update_workspace_settings
from backend.api.schemas.contracts import UpdateWorkspaceSettingsRequest
from backend.video_summary.infrastructure.config.settings import (
    load_settings,
    save_settings,
    replace_agent_retrieval_embedding_profile_settings,
)
from backend.video_summary.infrastructure.config.settings_service import EmbeddingModelInfo
from backend.video_summary.infrastructure.rag.rag_models import RagModelStatus
from tests._api_fixtures import make_api_container, make_workspace_services
from backend.video_summary.infrastructure.in_memory_progress_tracker import InMemoryProgressTracker
from backend.video_summary.infrastructure.rag.rag_models import RagModelManager
from tests import _path_setup  # noqa: F401


def test_embedding_profile_change_queues_durable_index_refresh(tmp_path):
    (tmp_path / "config").mkdir()
    config_path = tmp_path / "config" / "settings.toml"
    sample_path = Path(__file__).resolve().parents[4] / "config" / "settings.toml.example"
    config_path.write_text(sample_path.read_text(encoding="utf-8"), encoding="utf-8")
    (tmp_path / ".env").write_text("EMBEDDING_API_KEY=key\n", encoding="utf-8")
    base_settings = load_settings(config_path, tmp_path)
    container = Mock()
    container.config_path = config_path
    container.root_dir = tmp_path
    container.settings_service = Mock()
    payload = {
        field: getattr(base_settings, field)
        for field in base_settings.__dataclass_fields__
    }
    payload.update(
        theme=base_settings.workspace_ui.theme,
        show_takeaways=base_settings.workspace_ui.show_takeaways,
        transcript_enhancement_enabled=base_settings.asr.transcript_enhancement_enabled,
        asr_model_quality=base_settings.asr.faster_whisper.model_size,
        transcription_mode=base_settings.asr.faster_whisper.transcription_mode,
        rag_embedding_device=base_settings.agent_retrieval.embedding_device,
        rag_embedding_provider="openai_compatible",
        rag_embedding_model="text-embedding-test",
        rag_embedding_endpoint="https://embedding.example/v1/embeddings",
        rag_embedding_dimensions=4,
        rag_embedding_api_key="key",
        rag_max_hits=base_settings.agent_retrieval.max_hits,
        rag_rerank_enabled=base_settings.agent_retrieval.rerank_enabled,
        window_tokens=base_settings.agent_context.window_tokens,
        answer_detail_level=base_settings.agent_context.answer_detail_level,
        reasoning_effort=base_settings.agent_context.reasoning_effort,
        video_generation_concurrency=base_settings.generation.video_generation_concurrency,
        web_search_enabled=base_settings.web_search.enabled,
        asr_provider=base_settings.asr.provider,
        asr_cloud_model=base_settings.asr.aliyun_bailian.model,
        asr_base_url=base_settings.asr.aliyun_bailian.base_url,
        has_asr_api_key=True,
        asr_api_key_masked="****",
        has_rag_embedding_api_key=True,
        rag_embedding_api_key_masked="****",
        auto_generate_artifacts=list(base_settings.generation.auto_generate_artifacts),
    )
    request = UpdateWorkspaceSettingsRequest.model_validate(payload)
    container.settings_service.update_workspace_settings.side_effect = lambda **kwargs: _apply_embedding_profile(
        config_path,
        tmp_path,
        kwargs,
    )

    asyncio.run(update_workspace_settings(
        request=request,
        container=container,
        services=Mock(),
        context=WorkspaceContext("workspace", "actor", "request"),
    ))

    container.job_repository.request_index_refresh.assert_called_once_with("workspace")


def _apply_embedding_profile(config_path, root, kwargs):
    settings = load_settings(config_path, root)
    save_settings(config_path, replace_agent_retrieval_embedding_profile_settings(
        settings,
        embedding_provider=kwargs["rag_embedding_provider"],
        embedding_model=kwargs["rag_embedding_model"],
        embedding_endpoint=kwargs["rag_embedding_endpoint"],
        embedding_dimensions=kwargs["rag_embedding_dimensions"],
    ))
    updated = load_settings(config_path, root)
    return Mock(
        theme=updated.workspace_ui.theme,
        show_takeaways=updated.workspace_ui.show_takeaways,
        transcript_enhancement_enabled=updated.asr.transcript_enhancement_enabled,
        asr_provider=updated.asr.provider,
        asr_model_quality=updated.asr.faster_whisper.model_size,
        transcription_mode=updated.asr.faster_whisper.transcription_mode,
        asr_cloud_model=updated.asr.aliyun_bailian.model,
        asr_base_url=updated.asr.aliyun_bailian.base_url,
        has_asr_api_key=True,
        asr_api_key_masked="****",
        rag_embedding_device=updated.agent_retrieval.embedding_device,
        rag_embedding_provider=updated.agent_retrieval.embedding_provider,
        rag_embedding_model=updated.agent_retrieval.embedding_model,
        rag_embedding_endpoint=updated.agent_retrieval.embedding_endpoint,
        rag_embedding_dimensions=updated.agent_retrieval.embedding_dimensions,
        has_rag_embedding_api_key=True,
        rag_embedding_api_key_masked="****",
        rag_max_hits=updated.agent_retrieval.max_hits,
        rag_rerank_enabled=updated.agent_retrieval.rerank_enabled,
        window_tokens=updated.agent_context.window_tokens,
        answer_detail_level=updated.agent_context.answer_detail_level,
        reasoning_effort=updated.agent_context.reasoning_effort,
        talk_custom_prompt=updated.agent_context.talk_custom_prompt,
        video_generation_concurrency=updated.generation.video_generation_concurrency,
        chapter_visual_mode=updated.generation.chapter_visual_mode,
        max_visual_input_images=updated.generation.max_visual_input_images,
        note_visual_mode=updated.generation.note_visual_mode,
        ai_summary_multimodal_enabled=updated.generation.ai_summary_multimodal_enabled,
        mindmap_visual_input=updated.generation.mindmap_visual_input,
        cards_visual_input=updated.generation.cards_visual_input,
        note_max_images=updated.generation.note_max_images,
        auto_generate_artifacts=updated.generation.auto_generate_artifacts,
        web_search_enabled=updated.web_search.enabled,
        chaoxing_request_delay_seconds=updated.external_import.chaoxing.request_delay_seconds,
        chaoxing_init_course_delay_seconds=updated.external_import.chaoxing.init_course_delay_seconds,
        output_language=updated.generation.output_language,
    )


def test_embedding_connection_test_uses_draft_and_does_not_invalidate_cached_index():
    services = make_workspace_services()
    container = make_api_container(services=services)
    container.settings_service.test_embedding_settings.return_value = "云端 Embedding 连接正常。"
    client = TestClient(create_app(container))

    response = client.post(
        "/api/settings/embedding/test",
        json={
            "rag_embedding_provider": "openai_compatible",
            "rag_embedding_model": "text-embedding-test",
            "rag_embedding_endpoint": "https://embedding.example/v1/embeddings",
            "rag_embedding_dimensions": 4,
            "rag_embedding_api_key": "draft-key",
        },
    )

    assert response.status_code == 200
    assert response.json() == {"ok": True, "message": "云端 Embedding 连接正常。"}
    kwargs = container.settings_service.test_embedding_settings.call_args.kwargs
    assert kwargs["rag_embedding_api_key"] == "draft-key"


def test_embedding_model_discovery_route_returns_model_metadata():
    services = make_workspace_services()
    container = make_api_container(services=services)
    container.settings_service.list_embedding_models.return_value = [
        EmbeddingModelInfo(
            id="BAAI/bge-m3",
            kind="embedding",
            default_dimensions=1024,
            supported_dimensions=(1024,),
            owned_by="BAAI",
        )
    ]
    client = TestClient(create_app(container))

    response = client.post(
        "/api/settings/embedding/models",
        json={
            "rag_embedding_provider": "openai_compatible",
            "rag_embedding_endpoint": "https://emrank.tech/v1",
            "rag_embedding_api_key": "draft-key",
        },
    )

    assert response.status_code == 200
    assert response.json() == {
        "models": [
            {
                "id": "BAAI/bge-m3",
                "kind": "embedding",
                "default_dimensions": 1024,
                "supported_dimensions": [1024],
                "owned_by": "BAAI",
            }
        ]
    }
    kwargs = container.settings_service.list_embedding_models.call_args.kwargs
    assert kwargs["rag_embedding_endpoint"] == "https://emrank.tech/v1"
    assert kwargs["rag_embedding_api_key"] == "draft-key"


def test_cloud_embedding_provider_hides_local_embedding_model_but_keeps_reranker(tmp_path):
    (tmp_path / "config").mkdir()
    config_path = tmp_path / "config" / "settings.toml"
    sample_path = Path(__file__).resolve().parents[4] / "config" / "settings.toml.example"
    config_path.write_text(sample_path.read_text(encoding="utf-8"), encoding="utf-8")
    (tmp_path / ".env").write_text("EMBEDDING_API_KEY=key\n", encoding="utf-8")
    settings = load_settings(config_path, tmp_path)
    save_settings(
        config_path,
        replace_agent_retrieval_embedding_profile_settings(
            settings,
            embedding_provider="openai_compatible",
            embedding_model="text-embedding-test",
            embedding_endpoint="https://embedding.example/v1/embeddings",
            embedding_dimensions=4,
        ),
    )

    def model(key):
        return RagModelStatus(
            key=key,
            label=key,
            repo_id=f"example/{key}",
            local_path="",
            purpose="test",
            downloaded=False,
            status="idle",
            progress=None,
            detail=None,
            error=None,
        )

    class LocalRagModelManager:
        def list_models(self, keys=None):
            selected = ("embedding", "reranker") if keys is None else tuple(keys)
            return [model(key) for key in selected]

    container = replace(
        make_api_container(),
        config_path=config_path,
        root_dir=tmp_path,
        rag_model_manager=LocalRagModelManager(),
    )
    context = container.context_provider.get_context(request_id="test")

    models = list_rag_models(container, context)

    assert [model.key for model in models] == ["reranker"]


def test_cloud_embedding_provider_lists_reranker_without_importing_fastembed(tmp_path, monkeypatch):
    (tmp_path / "config").mkdir()
    config_path = tmp_path / "config" / "settings.toml"
    sample_path = Path(__file__).resolve().parents[4] / "config/settings.toml.example"
    config_path.write_text(sample_path.read_text(encoding="utf-8"), encoding="utf-8")
    (tmp_path / ".env").write_text("EMBEDDING_API_KEY=key\n", encoding="utf-8")
    settings = load_settings(config_path, tmp_path)
    save_settings(
        config_path,
        replace_agent_retrieval_embedding_profile_settings(
            settings,
            embedding_provider="openai_compatible",
            embedding_model="text-embedding-test",
            embedding_endpoint="https://embedding.example/v1/embeddings",
            embedding_dimensions=4,
        ),
    )
    monkeypatch.setitem(sys.modules, "fastembed", None)
    fastembed_modules_before = {
        name for name in sys.modules if name == "fastembed" or name.startswith("fastembed.")
    }
    container = make_api_container(
        config_path=config_path,
        root_dir=tmp_path,
        rag_model_manager=RagModelManager(
            root_dir=tmp_path,
            progress_tracker=InMemoryProgressTracker(),
        ),
    )
    context = container.context_provider.get_context(request_id="test")

    models = list_rag_models(container, context)

    assert [model.key for model in models] == ["reranker"]
    fastembed_modules_after = {
        name for name in sys.modules if name == "fastembed" or name.startswith("fastembed.")
    }
    assert fastembed_modules_after == fastembed_modules_before
