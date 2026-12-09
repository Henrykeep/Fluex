from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import gettempdir
from dataclasses import replace
from types import SimpleNamespace
from backend.video_summary.infrastructure.config.settings import load_settings

from tests import _path_setup  # noqa: F401

from backend.api.adapters.rag_retrieval_proxy import _RagModelAwareRetrievalService
from backend.video_summary.infrastructure.rag.rag_models import RAG_EMBEDDING_REQUIRED_MESSAGE


class RagRetrievalProxyTests(unittest.TestCase):
    def test_invalidate_discards_cached_service_instance(self) -> None:
        created_services: list[FakeSeriesRetrievalService] = []

        def factory() -> FakeSeriesRetrievalService:
            service = FakeSeriesRetrievalService()
            created_services.append(service)
            return service

        settings = load_settings(_path_setup.REPO_ROOT / "config/settings.toml.example", Path(gettempdir()))
        proxy = _RagModelAwareRetrievalService(
            rag_model_manager=FakeRagModelManager(),
            factory=factory,
            settings_loader=lambda: replace(
                settings, agent_retrieval=replace(settings.agent_retrieval, embedding_device="cpu", max_hits=5),
            ),
        )

        proxy.search(query="first")
        proxy.invalidate()
        proxy.search(query="second")

        self.assertEqual(len(created_services), 2)
        self.assertEqual(created_services[0].invalidate_calls, 1)

    def test_switching_to_cloud_provider_reuses_proxy_without_a_restart(self) -> None:
        settings = SimpleSettings("fastembed")
        manager = FakeRagModelManager(downloaded_keys={"reranker"})
        created_services: list[FakeSeriesRetrievalService] = []
        proxy = _RagModelAwareRetrievalService(
            rag_model_manager=manager,
            factory=lambda: self._append_service(created_services),
            settings_loader=lambda: settings,
        )

        with self.assertRaises(RuntimeError) as caught:
            proxy.search(query="first")
        self.assertEqual(str(caught.exception), RAG_EMBEDDING_REQUIRED_MESSAGE)

        settings.agent_retrieval.embedding_provider = "openai_compatible"
        self.assertEqual(proxy.search(query="second"), {"query": "second"})
        self.assertEqual(len(created_services), 1)

    @staticmethod
    def _append_service(created_services: list[FakeSeriesRetrievalService]) -> FakeSeriesRetrievalService:
        service = FakeSeriesRetrievalService()
        created_services.append(service)
        return service


class FakeSeriesRetrievalService:
    def __init__(self) -> None:
        self.invalidate_calls = 0

    def search(self, **kwargs):
        return kwargs

    def invalidate(self) -> None:
        self.invalidate_calls += 1


class FakeRagModelManager:
    def __init__(self, downloaded_keys: set[str] | None = None) -> None:
        self.downloaded_keys = downloaded_keys if downloaded_keys is not None else {"embedding", "reranker"}

    def is_downloaded(self, key: str) -> bool:
        return key in self.downloaded_keys


class SimpleSettings:
    def __init__(self, embedding_provider: str) -> None:
        self.agent_retrieval = SimpleNamespace(embedding_provider=embedding_provider)
        self.agent_retrieval.embedding_device = "cpu"


if __name__ == "__main__":
    unittest.main()
