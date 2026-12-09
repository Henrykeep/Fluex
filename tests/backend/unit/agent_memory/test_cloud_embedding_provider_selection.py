from __future__ import annotations

import sys
import types
import unittest
from dataclasses import replace

from backend.video_summary.infrastructure.rag.agent_memory import retrieval


class CloudEmbeddingProviderSelectionTests(unittest.TestCase):
    def test_openai_compatible_builds_api_embedding_without_fastembed_import(self) -> None:
        fastembed = types.ModuleType("fastembed")
        sys.modules["fastembed"] = fastembed
        try:
            model = retrieval._build_embed_model_from_settings(
                retrieval_settings=_settings("openai_compatible"),
            )

            self.assertEqual(model.model_name, "text-embedding-test")
            self.assertFalse(hasattr(fastembed, "TextEmbedding"))
        finally:
            sys.modules.pop("fastembed", None)

    def test_openai_compatible_normalizes_base_url_to_embeddings_endpoint(self) -> None:
        settings = replace(_settings("openai_compatible"), embedding_endpoint="https://emrank.tech/v1")

        model = retrieval._build_embed_model_from_settings(retrieval_settings=settings)

        self.assertEqual(model._settings.endpoint, "https://emrank.tech/v1/embeddings")

    def test_fastembed_branch_only_loads_local_model_when_selected(self) -> None:
        calls: list[dict] = []

        def fake_build(**kwargs):
            calls.append(kwargs)
            result = object()
            calls[-1]["result"] = result
            return result

        original_build = retrieval.build_fastembed_embedding
        retrieval.build_fastembed_embedding = fake_build
        try:
            model = retrieval._build_embed_model_from_settings(
                retrieval_settings=_settings("fastembed"),
            )

            self.assertIs(model, calls[0]["result"])
            self.assertEqual(calls[0]["model_name"], "BAAI/bge-small-zh-v1.5")
        finally:
            retrieval.build_fastembed_embedding = original_build


def _settings(provider: str):
    from backend.video_summary.infrastructure.config.settings import AgentRetrievalSettings

    if provider == "openai_compatible":
        return AgentRetrievalSettings(
            embedding_provider="openai_compatible",
            embedding_model="text-embedding-test",
            embedding_device="cpu",
            embedding_batch_size=8,
            max_hits=5,
            rerank_enabled=False,
            embedding_endpoint="https://embedding.example/v1/embeddings",
            embedding_api_key="key",
            embedding_dimensions=4,
        )
    return AgentRetrievalSettings(
        embedding_provider="fastembed",
        embedding_model="BAAI/bge-small-zh-v1.5",
        embedding_device="cpu",
        embedding_batch_size=8,
        max_hits=5,
        rerank_enabled=False,
    )


if __name__ == "__main__":
    unittest.main()
