"""GET /api/series/{id}/exports/{kind}/markdown 的批量导出契约。"""

from fastapi.testclient import TestClient

from backend.local.http.app import create_app
from backend.video_summary.library.usecases.series_exports import SeriesExportMarkdownItem
from tests._api_fixtures import get_test_services, make_api_container


def _client():
    container = make_api_container()
    service = get_test_services(container).render_series_export_markdown
    return TestClient(create_app(container)), service


def test_batch_export_returns_items_for_the_requested_videos() -> None:
    client, service = _client()
    service.run.return_value = [
        SeriesExportMarkdownItem(video_id="BV1", title="One", status="exported", markdown="# One\n"),
        SeriesExportMarkdownItem(video_id="BV2", title="Two", status="missing",
                                 error="summary not found for video 's1/BV2'"),
    ]

    response = client.get("/api/series/s1/exports/mixed/markdown?video_ids=BV1,BV2,BV2")

    assert response.status_code == 200
    assert response.json() == {"items": [
        {"video_id": "BV1", "title": "One", "status": "exported", "markdown": "# One\n"},
        {"video_id": "BV2", "title": "Two", "status": "missing", "error": "summary not found for video 's1/BV2'"},
    ]}
    service.run.assert_called_once_with("s1", "mixed", ["BV1", "BV2"])


def test_batch_export_maps_invalid_kind_to_400_and_missing_series_to_404() -> None:
    client, service = _client()
    service.run.side_effect = ValueError("unsupported markdown export kind 'srt'")
    assert client.get("/api/series/s1/exports/srt/markdown").status_code == 400

    service.run.side_effect = LookupError("series not found 's1'")
    assert client.get("/api/series/s1/exports/mixed/markdown").status_code == 404
