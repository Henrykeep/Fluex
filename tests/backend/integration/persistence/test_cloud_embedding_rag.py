from __future__ import annotations

import json
import sys
import types
from pathlib import Path

import httpx
import pytest

from backend.api.di.bootstrap import build_host_container
from backend.api.di.sql_workspace_services import SqlWorkspaceServicesProvider
from backend.core.capabilities import CapabilitySet
from backend.core.quota import NoopUsageMeter, UnlimitedQuotaGuard
from backend.local.composition import LocalWorkspaceContextProvider
from backend.video_summary.infrastructure.config.settings import (
    load_settings,
    save_settings,
)
from backend.video_summary.infrastructure.rag.agent_memory.retrieval import (
    SeriesRetrievalService,
)


class FakeEmbeddingTransport(httpx.BaseTransport):
    """OpenAI-compatible transport whose vectors encode the input text."""

    def __init__(self):
        self.requests: list[httpx.Request] = []

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        payload = json.loads(request.content.decode("utf-8"))
        data = [
            {"index": index, "embedding": [float(len(text) % 128), 1.0]}
            for index, text in enumerate(payload["input"])
        ]
        return httpx.Response(200, json={"data": data}, request=request)


@pytest.fixture
def cloud_environment(stored_video, mysql_sessions, tmp_path, monkeypatch):
    workspace, _, _ = stored_video
    (tmp_path / "config").mkdir()
    config_path = tmp_path / "config" / "settings.toml"
    sample_path = Path(__file__).resolve().parents[4] / "config" / "settings.toml.example"
    config_path.write_text(sample_path.read_text(encoding="utf-8"), encoding="utf-8")
    settings = load_settings(config_path, tmp_path)
    settings = _replace_embedding(
        settings,
        provider="openai_compatible",
        model="text-embedding-test",
        endpoint="https://embedding.example/v1/embeddings",
        dimensions=2,
    )
    save_settings(config_path, settings)
    (tmp_path / ".env").write_text("EMBEDDING_API_KEY=embedding-key\n", encoding="utf-8")

    fake_fastembed = types.ModuleType("fastembed")
    monkeypatch.setitem(sys.modules, "fastembed", fake_fastembed)
    transport = FakeEmbeddingTransport()
    client = httpx.Client(transport=transport)
    provider = SqlWorkspaceServicesProvider(
        session_factory=mysql_sessions,
        blob_store=workspace._blobs,
        data_root=tmp_path,
    )
    container = build_host_container(
        root_dir=tmp_path,
        session_factory=mysql_sessions,
        workspace_services_provider=provider,
        quota_guard=UnlimitedQuotaGuard(),
        usage_meter=NoopUsageMeter(),
        capabilities=CapabilitySet(),
    )
    container = _replace(container, model_http_client=client)
    provider.install_host(container)
    context = LocalWorkspaceContextProvider(workspace_id=workspace.workspace_id).get_context(
        request_id="cloud-embedding-test"
    )
    services = provider.get_services(context)
    yield workspace, container, services, transport
    client.close()


def test_cloud_embedding_retrieval_and_profile_switch_are_isolated(cloud_environment):
    workspace, container, services, transport = cloud_environment
    series_id = workspace.list_series()[0].id
    video_id = workspace.list_series()[0].videos[0].id
    workspace.create_video_note(
        series_id,
        video_id,
        title="Cloud note",
        content="cloud embedding retrieval evidence",
        source="manual",
    )

    service = _retrieval_service(services, container)
    service.refresh_all()

    assert transport.requests
    assert "fastembed" in sys.modules
    assert not hasattr(sys.modules["fastembed"], "TextEmbedding")
    result = service.search(
        scope_type="series",
        series_id=series_id,
        video_id="",
        query="cloud embedding retrieval evidence",
        target_source="notes",
        expand_context=False,
        context_window_seconds=0,
        max_hits=5,
    )
    assert result["hits"]
    index_dir = services.linked_series_workspace.cache_root / "rag-index" / "test"
    profile = json.loads((index_dir / "embedding-profile.json").read_text(encoding="utf-8"))
    assert profile["provider"] == "openai_compatible"
    assert profile["dimensions"] == 2

    settings = load_settings(container.config_path, container.root_dir)
    save_settings(
        container.config_path,
        _replace_embedding(
            settings,
            provider="openai_compatible",
            model="text-embedding-changed",
            endpoint="https://embedding.example/v1/embeddings",
            dimensions=2,
        ),
    )
    container.job_repository.request_index_refresh(workspace.workspace_id)
    changed_service = _retrieval_service(
        services,
        container,
        schedule_refresh=lambda: None,
        index_location=lambda: index_dir,
    )
    with pytest.raises(RuntimeError, match="profile changed"):
        changed_service.search(
            scope_type="series",
            series_id=series_id,
            video_id="",
            query="cloud embedding retrieval evidence",
            target_source="notes",
            expand_context=False,
            context_window_seconds=0,
            max_hits=5,
        )
    assert container.job_repository.index_refresh_plan(
        workspace.workspace_id
    ).revision > 0


def _replace(container, **changes):
    from dataclasses import replace

    return replace(container, **changes)


def _replace_embedding(settings, *, provider, model, endpoint, dimensions):
    from dataclasses import replace

    return replace(
        settings,
        agent_retrieval=replace(
            settings.agent_retrieval,
            embedding_provider=provider,
            embedding_model=model,
            embedding_endpoint=endpoint,
            embedding_dimensions=dimensions,
            embedding_api_key="embedding-key",
            rerank_enabled=False,
        ),
    )


def _retrieval_service(services, container, *, schedule_refresh=None, index_location=None):
    return SeriesRetrievalService(
        workspace=services.linked_series_workspace,
        db_uri=str(services.linked_series_workspace.cache_root / "rag-index" / "test"),
        root_dir=container.root_dir,
        model_http_client=container.model_http_client,
        reranker=None,
        rerank_enabled=False,
        schedule_refresh=schedule_refresh,
        index_location=index_location,
    )
