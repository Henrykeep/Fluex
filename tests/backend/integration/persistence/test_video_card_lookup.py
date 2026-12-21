"""Single-video card lookup used by video-scoped API endpoints."""

from __future__ import annotations


def test_get_video_card_matches_the_listed_card(stored_video):
    workspace, series_id, video_id = stored_video
    listed = next(series for series in workspace.list_series() if series.id == series_id).videos[0]

    assert workspace.get_video_card(series_id, video_id) == listed


def test_get_video_card_returns_none_for_a_missing_video(stored_video):
    workspace, series_id, _video_id = stored_video

    assert workspace.get_video_card(series_id, "missing-video") is None
    assert workspace.get_video_card("missing-series", "missing-video") is None
