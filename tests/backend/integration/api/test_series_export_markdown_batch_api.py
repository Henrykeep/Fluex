"""GET /api/series/{id}/exports/{kind}/markdown 的批量导出契约。"""

import asyncio
import unittest.mock

import httpx
from fastapi.testclient import TestClient

from backend.local.http.app import create_app
from backend.mcp import video_series_client as video_series_client_module
from backend.mcp.video_series_client import VideoSeriesBackendClient
from backend.video_summary.library.models import (
    LibrarySeriesDTO,
    LibraryVideoCardDTO,
    VideoLibraryDTO,
    WorkspaceDTO,
)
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


def test_mcp_multi_select_export_round_trips_through_the_real_route() -> None:
    """MCP 客户端发送的 video_ids 必须经真实 FastAPI 路由解析为完整子集，分块也不丢视频。"""
    container = make_api_container()
    services = get_test_services(container)
    services.list_video_library.run.return_value = VideoLibraryDTO(
        workspace=WorkspaceDTO(id="workspace-1", title="Test workspace"),
        series=[LibrarySeriesDTO(id="s1", title="Series", videos=[
            LibraryVideoCardDTO(id=video_id, title=video_id, source_name="", processed=True, status="ready")
            for video_id in ("BV1", "BV2", "BV3")
        ])],
    )
    received: list[list[str]] = []

    def render(series_id, export_kind, video_ids=None):
        received.append(list(video_ids or []))
        return [
            SeriesExportMarkdownItem(video_id=video_id, title=video_id, status="exported",
                                     markdown=f"# {video_id}\n")
            for video_id in (video_ids or [])
        ]

    services.render_series_export_markdown.run.side_effect = render

    async def export():
        client = VideoSeriesBackendClient(
            base_url="http://testserver",
            transport=httpx.ASGITransport(app=create_app(container)),
        )
        with unittest.mock.patch.object(video_series_client_module, "EXPORT_VIDEO_BATCH_SIZE", 2):
            return await client.export_series(series_id="s1", kind="mixed",
                                              video_ids=["BV1", "BV2", "BV3"])

    result = asyncio.run(export())

    assert [["BV1", "BV2"], ["BV3"]] == received
    assert ["BV1", "BV2", "BV3"] == [item["video_id"] for item in result["items"]]
    assert 3 == result["exported_count"]
    assert ["# BV1\n", "# BV2\n", "# BV3\n"] == [item["markdown"] for item in result["items"]]
