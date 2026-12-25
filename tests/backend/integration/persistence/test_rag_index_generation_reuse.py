"""检索服务在已发布 generation 内复用已加载的 LanceDB 索引。"""

from llama_index.core.embeddings import MockEmbedding

from backend.video_summary.infrastructure.rag.agent_memory import retrieval as retrieval_module
from backend.video_summary.infrastructure.rag.agent_memory.retrieval import SeriesRetrievalService


def _search(service, series_id, query):
    return service.search(
        scope_type="series",
        series_id=series_id,
        video_id="",
        query=query,
        target_source="notes",
        expand_context=False,
        context_window_seconds=0,
        max_hits=10,
    )


def test_search_reuses_loaded_index_until_generation_changes(stored_video, tmp_path, monkeypatch):
    workspace, series_id, video_id = stored_video
    note = workspace.create_video_note(series_id, video_id, title="Note", content="alpha marker", source="manual")
    embed = MockEmbedding(embed_dim=32)
    generation_a = tmp_path / "generation-a"
    SeriesRetrievalService(workspace=workspace, db_uri=str(generation_a), embed_model=embed).refresh_all()
    workspace.update_video_note(series_id, video_id, note.id, title="Note", content="beta marker")
    generation_b = tmp_path / "generation-b"
    SeriesRetrievalService(workspace=workspace, db_uri=str(generation_b), embed_model=embed).refresh_all()

    opens = []
    original_table_exists = retrieval_module._table_exists

    def counting_table_exists(db_uri, table_name):
        opens.append((str(db_uri), table_name))
        return original_table_exists(db_uri, table_name)

    monkeypatch.setattr(retrieval_module, "_table_exists", counting_table_exists)
    location = {"dir": generation_a}
    service = SeriesRetrievalService(
        workspace=workspace,
        db_uri=str(tmp_path / "unused-base"),
        embed_model=embed,
        schedule_refresh=lambda: None,
        index_location=lambda: location["dir"],
    )

    first = _search(service, series_id, "alpha marker")
    assert first["hits"] and all("alpha marker" in hit["text"] for hit in first["hits"])
    assert [path for path, _ in opens] == [str(generation_a)]

    second = _search(service, series_id, "alpha marker")
    assert second["hits"] == first["hits"]
    assert len(opens) == 1

    location["dir"] = generation_b
    third = _search(service, series_id, "beta marker")
    assert third["hits"] and all("beta marker" in hit["text"] for hit in third["hits"])
    assert [path for path, _ in opens] == [str(generation_a), str(generation_b)]


def _counting_opens(monkeypatch):
    opens = []
    original_table_exists = retrieval_module._table_exists

    def counting_table_exists(db_uri, table_name):
        opens.append(str(db_uri))
        return original_table_exists(db_uri, table_name)

    monkeypatch.setattr(retrieval_module, "_table_exists", counting_table_exists)
    return opens


def test_invalidate_forces_the_next_search_to_reload(stored_video, tmp_path, monkeypatch):
    workspace, series_id, video_id = stored_video
    workspace.create_video_note(series_id, video_id, title="Note", content="alpha marker", source="manual")
    embed = MockEmbedding(embed_dim=32)
    generation = tmp_path / "generation-a"
    SeriesRetrievalService(workspace=workspace, db_uri=str(generation), embed_model=embed).refresh_all()
    opens = _counting_opens(monkeypatch)
    service = SeriesRetrievalService(
        workspace=workspace,
        db_uri=str(tmp_path / "unused-base"),
        embed_model=embed,
        schedule_refresh=lambda: None,
        index_location=lambda: generation,
    )

    _search(service, series_id, "alpha marker")
    service.invalidate()
    reloaded = _search(service, series_id, "alpha marker")

    assert reloaded["hits"] and all("alpha marker" in hit["text"] for hit in reloaded["hits"])
    assert opens == [str(generation), str(generation)]
