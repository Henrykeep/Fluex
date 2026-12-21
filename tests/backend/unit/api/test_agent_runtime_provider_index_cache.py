"""Index health caching in the lazy agent runtime provider."""

from __future__ import annotations

import threading
from unittest.mock import Mock

from backend.api.adapters import agent_runtime_provider as provider_module
from backend.api.adapters.agent_runtime_provider import LazyAgentRuntimeProvider
from backend.video_summary.infrastructure.persistence.job_repository import IndexRefreshPlan


def _plan(*, revision=1, completed_revision=1, generation="gen-1"):
    return IndexRefreshPlan(revision, generation, (), completed_revision)


def _provider(tmp_path):
    return LazyAgentRuntimeProvider(root_dir=tmp_path, workspace=Mock(), session_store=Mock())


def _install_fake_health(monkeypatch, health=None):
    calls = []

    def inspect_index_health(**kwargs):
        calls.append(kwargs)
        result = health(kwargs) if callable(health) else health
        return result or {"index_state": "ready", "video_states": {}, "series_id": kwargs["series_id"]}

    monkeypatch.setattr(
        "backend.video_summary.infrastructure.rag.agent_memory.index_health.inspect_index_health",
        inspect_index_health,
    )
    monkeypatch.setattr(
        "backend.video_summary.infrastructure.rag.agent_memory.retrieval.build_embedding_profile",
        lambda settings: {},
    )
    monkeypatch.setattr(provider_module, "load_settings", lambda *args: Mock(agent_retrieval=Mock()))
    return calls


def test_repeated_polls_reuse_the_series_health_snapshot(tmp_path, monkeypatch):
    calls = _install_fake_health(monkeypatch)
    provider = _provider(tmp_path)
    plan = _plan()

    first = provider.inspect_workspace_indexes(plan, series_id="series-a")
    second = provider.inspect_workspace_indexes(plan, series_id="series-a")

    assert len(calls) == 1
    assert second == first
    assert second is not first


def test_callers_cannot_mutate_the_cached_snapshot(tmp_path, monkeypatch):
    calls = _install_fake_health(monkeypatch, health={"index_state": "ready", "video_states": {"video-1": "ready"}})
    provider = _provider(tmp_path)
    plan = _plan()

    first = provider.inspect_workspace_indexes(plan, series_id="series-a")
    first["video_states"]["video-1"] = "mutated"

    assert provider.inspect_workspace_indexes(plan, series_id="series-a")["video_states"] == {"video-1": "ready"}
    assert len(calls) == 1


def test_revision_generation_and_series_changes_recompute(tmp_path, monkeypatch):
    calls = _install_fake_health(monkeypatch)
    provider = _provider(tmp_path)

    provider.inspect_workspace_indexes(_plan(revision=1), series_id="series-a")
    provider.inspect_workspace_indexes(_plan(revision=2), series_id="series-a")
    provider.inspect_workspace_indexes(_plan(revision=1, generation="gen-2"), series_id="series-a")
    provider.inspect_workspace_indexes(_plan(revision=1), series_id="series-b")

    assert len(calls) == 4


def test_failed_health_is_not_cached(tmp_path, monkeypatch):
    calls = _install_fake_health(monkeypatch, health={"index_state": "failed", "video_states": {}, "index_error": "x"})
    provider = _provider(tmp_path)
    plan = _plan()

    provider.inspect_workspace_indexes(plan, series_id="series-a")
    provider.inspect_workspace_indexes(plan, series_id="series-a")

    assert len(calls) == 2


def test_invalidation_forces_recompute(tmp_path, monkeypatch):
    calls = _install_fake_health(monkeypatch)
    provider = _provider(tmp_path)
    plan = _plan()

    provider.inspect_workspace_indexes(plan, series_id="series-a")
    provider.invalidate_workspace_indexes()
    provider.inspect_workspace_indexes(plan, series_id="series-a")

    assert len(calls) == 2


def test_invalidation_during_an_in_flight_inspection_discards_the_result(tmp_path, monkeypatch):
    started = threading.Event()
    release = threading.Event()

    def blocking_health(kwargs):
        if not started.is_set():
            started.set()
            assert release.wait(timeout=5)
        return {"index_state": "ready", "video_states": {}, "series_id": kwargs["series_id"]}

    calls = _install_fake_health(monkeypatch, health=blocking_health)
    provider = _provider(tmp_path)
    plan = _plan()
    result = {}

    def inspect():
        result["health"] = provider.inspect_workspace_indexes(plan, series_id="series-a")

    thread = threading.Thread(target=inspect)
    thread.start()
    assert started.wait(timeout=5)
    provider.invalidate_workspace_indexes()
    release.set()
    thread.join(timeout=5)
    assert not thread.is_alive()
    assert result["health"]["index_state"] == "ready"

    provider.inspect_workspace_indexes(plan, series_id="series-a")

    assert len(calls) == 2


def test_cache_expires_after_the_ttl(tmp_path, monkeypatch):
    calls = _install_fake_health(monkeypatch)
    monkeypatch.setattr(provider_module, "INDEX_HEALTH_CACHE_TTL_SECONDS", 0.0)
    provider = _provider(tmp_path)
    plan = _plan()

    provider.inspect_workspace_indexes(plan, series_id="series-a")
    provider.inspect_workspace_indexes(plan, series_id="series-a")

    assert len(calls) == 2
