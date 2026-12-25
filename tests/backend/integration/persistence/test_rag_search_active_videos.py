"""Search keeps only hits from videos that are still visible, without loading every series."""

from llama_index.core.embeddings import MockEmbedding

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
        max_hits=5,
    )


def _forbid_library_scan(monkeypatch, workspace):
    def fail_scan():
        raise AssertionError("search must not scan every series")

    monkeypatch.setattr(workspace, "list_series", fail_scan)


def test_search_keeps_hits_without_scanning_the_library(stored_video, tmp_path, monkeypatch):
    workspace, series_id, video_id = stored_video
    phrase = "unique active phrase"
    workspace.create_video_note(series_id, video_id, title="Searchable", content=phrase, source="manual")
    service = SeriesRetrievalService(
        workspace=workspace,
        db_uri=str(tmp_path),
        embed_model=MockEmbedding(embed_dim=32),
    )
    service.refresh_all()

    _forbid_library_scan(monkeypatch, workspace)
    result = _search(service, series_id, phrase)

    assert [hit["video_id"] for hit in result["hits"]] == [video_id]


def test_search_still_drops_hits_for_deleted_videos(stored_video, tmp_path, monkeypatch):
    workspace, series_id, video_id = stored_video
    phrase = "deleted search phrase"
    workspace.create_video_note(series_id, video_id, title="Searchable", content=phrase, source="manual")
    service = SeriesRetrievalService(
        workspace=workspace,
        db_uri=str(tmp_path),
        embed_model=MockEmbedding(embed_dim=32),
    )
    service.refresh_all()
    assert workspace.delete_video(series_id, video_id)

    _forbid_library_scan(monkeypatch, workspace)
    result = _search(service, series_id, phrase)

    assert result["hits"] == []
