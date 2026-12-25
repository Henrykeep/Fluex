"""Single-series and single-video card lookups used by agent and API paths."""

from __future__ import annotations

from sqlalchemy import text

from backend.core.ids import new_ulid
from backend.video_summary.infrastructure.persistence.control_plane_repository import SqlControlPlaneRepository
from backend.video_summary.infrastructure.persistence.models import Artifact
from backend.video_summary.library.linked_models import LinkedSeries, LinkedVideo


def _listed_card(workspace, series_id):
    return next(series for series in workspace.list_series() if series.id == series_id).videos[0]


def _add_artifact(mysql_sessions, workspace, *, series_id, video_id, kind, filename, sha256):
    with mysql_sessions.begin() as session:
        session.add(Artifact(
            id=new_ulid(), workspace_id=workspace.workspace_id, series_id=series_id, video_id=video_id,
            kind=kind, blob_key=f"tests/{video_id}/{kind}/{filename}", sha256=sha256, byte_size=1,
            media_type="image/jpeg",
        ))


def test_get_video_card_matches_the_listed_card(stored_video):
    workspace, series_id, video_id = stored_video
    listed = _listed_card(workspace, series_id)

    assert workspace.get_video_card(series_id, video_id) == listed


def test_get_video_card_matches_the_listed_card_with_a_cover(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    _add_artifact(mysql_sessions, workspace, series_id=series_id, video_id=video_id, kind="cover",
                  filename="cover.jpg", sha256="c" * 64)
    listed = _listed_card(workspace, series_id)

    card = workspace.get_video_card(series_id, video_id)

    assert card == listed
    assert card.cover_url.endswith("?v=" + "c" * 12)


def test_get_video_card_matches_the_listed_card_with_a_chapter_screenshot(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    _add_artifact(mysql_sessions, workspace, series_id=series_id, video_id=video_id, kind="screenshot",
                  filename="chapter-01.jpg", sha256="s" * 64)
    listed = _listed_card(workspace, series_id)

    card = workspace.get_video_card(series_id, video_id)

    assert card == listed
    assert card.cover_url.endswith("?v=" + "s" * 12)


def test_get_video_card_matches_the_listed_card_for_a_linked_series(stored_video):
    workspace, _series_id, _video_id = stored_video
    # No cover URL: LinkedCoverSync sweeps every workspace in the shared test
    # database, and a pending URL here would leak into other tests' fetch counts.
    series_id = workspace.save_linked_series(LinkedSeries(
        series_id=new_ulid(), title="Linked", cover_url="", source_url="https://example/series",
        videos=[LinkedVideo(source_id="BV1card", item_index=2, title="Episode",
                            cover_url="", duration_seconds=90, source_url="https://example/video")],
    )).series_id
    listed = _listed_card(workspace, series_id)

    card = workspace.get_video_card(series_id, listed.id)

    assert card == listed
    assert card.is_linked is True
    assert card.source_id == "BV1card"


def test_get_video_card_returns_none_for_a_missing_video(stored_video):
    workspace, series_id, _video_id = stored_video

    assert workspace.get_video_card(series_id, "missing-video") is None
    assert workspace.get_video_card("missing-series", "missing-video") is None


def test_get_series_matches_the_listed_series(stored_video):
    workspace, series_id, _video_id = stored_video
    listed = next(series for series in workspace.list_series() if series.id == series_id)

    assert workspace.get_series(series_id) == listed
    assert workspace.get_series("missing-series") is None


def test_get_series_matches_the_listed_series_with_a_cover(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    _add_artifact(mysql_sessions, workspace, series_id=series_id, video_id=video_id, kind="cover",
                  filename="cover.jpg", sha256="g" * 64)
    listed = next(series for series in workspace.list_series() if series.id == series_id)

    card = workspace.get_series(series_id)

    assert card == listed
    assert card.videos[0].cover_url.endswith("?v=" + "g" * 12)


def test_get_series_matches_the_listed_series_with_a_chapter_screenshot(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    _add_artifact(mysql_sessions, workspace, series_id=series_id, video_id=video_id, kind="screenshot",
                  filename="chapter-01.jpg", sha256="q" * 64)
    listed = next(series for series in workspace.list_series() if series.id == series_id)

    card = workspace.get_series(series_id)

    assert card == listed
    assert card.videos[0].cover_url.endswith("?v=" + "q" * 12)


def test_get_series_matches_the_listed_series_for_a_linked_series(stored_video):
    workspace = stored_video[0]
    series_id = workspace.save_linked_series(LinkedSeries(
        series_id=new_ulid(), title="Linked", cover_url="", source_url="https://example/series",
        videos=[LinkedVideo(source_id="BV1series", item_index=1, title="Episode",
                            cover_url="", duration_seconds=90, source_url="https://example/video")],
    )).series_id
    listed = next(series for series in workspace.list_series() if series.id == series_id)

    card = workspace.get_series(series_id)

    assert card == listed
    assert card.is_linked is True


def test_list_active_video_ids_tracks_visibility(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    other = SqlControlPlaneRepository(mysql_sessions).create_video(
        series_id=series_id, title="Second", source_kind="local")

    assert workspace.list_active_video_ids(series_id) == {video_id, other}
    assert workspace.list_active_video_ids("missing-series") == set()

    assert workspace.delete_video(series_id, other)
    assert workspace.list_active_video_ids(series_id) == {video_id}

    with mysql_sessions.begin() as session:
        session.execute(text("UPDATE series SET import_published=0 WHERE id=:id"), {"id": series_id})
    assert workspace.list_active_video_ids(series_id) == set()
