from __future__ import annotations

import unittest
import unittest.mock
import json
import tempfile
from pathlib import Path
from typing import Any

import httpx

from backend.mcp import video_series_client as video_series_client_module
from backend.mcp.video_series_client import BackendApiError, VideoSeriesBackendClient, _overall_status


class VideoSeriesBackendClientTests(unittest.IsolatedAsyncioTestCase):
    async def test_get_project_status_returns_health_and_series_summary(self) -> None:
        seen_paths: list[str] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            seen_paths.append(request.url.path)
            if request.url.path == "/api/health":
                return httpx.Response(200, json={"status": "ok"})
            if request.url.path == "/api/videos":
                return httpx.Response(
                    200,
                    json={
                        "workspace": {"id": "workspace", "title": "Workspace"},
                        "series": [
                            {
                                "id": "agent-transformer",
                                "title": "Transformer 入门",
                                "is_linked": True,
                                "is_agent_managed": True,
                                "source_url": "",
                                "videos": [
                                    {"id": "BV1", "title": "One", "processed": True, "is_linked": True},
                                    {"id": "BV2", "title": "Two", "processed": False, "is_linked": True},
                                ],
                            }
                        ],
                    },
                )
            return httpx.Response(404, json={"detail": "not found"})

        client = VideoSeriesBackendClient(transport=httpx.MockTransport(handler))

        result = await client.get_project_status()

        self.assertEqual(["/api/health", "/api/videos"], seen_paths)
        self.assertEqual("ok", result["backend"]["status"])
        self.assertEqual("unknown", result["bilibili"]["cookie_configured"])
        self.assertEqual(
            {
                "id": "agent-transformer",
                "title": "Transformer 入门",
                "video_count": 2,
                "processed_count": 1,
                "linked_count": 2,
                "is_agent_managed": True,
            },
            result["series"][0],
        )

    async def test_create_series_posts_to_agent_series_api(self) -> None:
        seen_requests: list[tuple[str, bytes]] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            seen_requests.append((request.url.path, request.read()))
            return httpx.Response(
                200,
                json={
                    "id": "agent-transformer",
                    "title": "Transformer 入门",
                    "videos": [],
                    "is_linked": True,
                    "is_agent_managed": True,
                    "source_url": "",
                },
            )

        client = VideoSeriesBackendClient(transport=httpx.MockTransport(handler))

        result = await client.create_series(title="Transformer 入门")

        self.assertEqual("/api/agent/series", seen_requests[0][0])
        self.assertEqual(
            {"series_id": "agent-transformer", "title": "Transformer 入门", "is_agent_managed": True, "videos": []},
            result,
        )

    async def test_add_series_videos_uses_existing_single_video_resolve_api(self) -> None:
        seen_payloads: list[Any] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            payload = json.loads(request.read().decode("utf-8"))
            seen_payloads.append(payload)
            return httpx.Response(
                200,
                json={
                    "id": payload["url"].rstrip("/").split("/")[-1],
                    "title": "Resolved",
                    "source_name": "source.mp4",
                    "source_type": "video",
                    "processed": False,
                    "status": "linked",
                    "is_linked": True,
                },
            )

        client = VideoSeriesBackendClient(transport=httpx.MockTransport(handler))

        result = await client.add_series_videos(
            series_id="agent-transformer",
            videos=[
                {"url": "https://www.bilibili.com/video/BV1"},
                {"url": "https://www.bilibili.com/video/BV2"},
            ],
        )

        self.assertEqual(
            [
                {"url": "https://www.bilibili.com/video/BV1", "target_series_id": "agent-transformer"},
                {"url": "https://www.bilibili.com/video/BV2", "target_series_id": "agent-transformer"},
            ],
            seen_payloads,
        )
        self.assertEqual(2, result["added_count"])
        self.assertEqual(0, result["failed_count"])
        self.assertEqual(["BV1", "BV2"], [item["video_id"] for item in result["items"]])

    async def test_add_series_videos_routes_youtube_and_douyin_urls_by_hostname(self) -> None:
        seen_paths: list[str] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            seen_paths.append(request.url.path)
            return httpx.Response(200, json={"id": "video", "title": "Resolved"})

        client = VideoSeriesBackendClient(transport=httpx.MockTransport(handler))

        result = await client.add_series_videos(
            series_id="agent-external",
            videos=[
                {"url": "https://www.youtube.com/watch?v=video"},
                {"url": "https://www.douyin.com/video/751234567890"},
            ],
        )

        self.assertEqual(
            ["/api/linked/youtube/resolve/video", "/api/linked/douyin/resolve/video"],
            seen_paths,
        )
        self.assertEqual(2, result["added_count"])

    async def test_import_local_series_sends_file_paths_to_path_import_api(self) -> None:
        seen_request: dict[str, str] = {}

        async def handler(request: httpx.Request) -> httpx.Response:
            seen_request["path"] = request.url.path
            seen_request["content_type"] = request.headers["content-type"]
            seen_request["body"] = request.read().decode("utf-8", errors="replace")
            return httpx.Response(
                200,
                json={
                    "id": "audio-course",
                    "title": "Audio Course",
                    "videos": [{"id": "lesson-1", "title": "lesson-1", "source_type": "audio"}],
                    "is_linked": False,
                    "is_agent_managed": False,
                    "source_url": "",
                },
            )

        with tempfile.TemporaryDirectory() as temp_dir:
            media_path = Path(temp_dir) / "lesson-1.mp3"
            media_path.write_bytes(b"audio")
            client = VideoSeriesBackendClient(transport=httpx.MockTransport(handler))

            result = await client.import_local_series(title="Audio Course", file_paths=[str(media_path)])

        self.assertEqual("/api/import/local/series/from-paths", seen_request["path"])
        self.assertIn("application/json", seen_request["content_type"])
        self.assertIn("Audio Course", seen_request["body"])
        self.assertEqual("copy", json.loads(seen_request["body"])["storage_mode"])
        self.assertIn("lesson-1.mp3", seen_request["body"])
        self.assertEqual("audio-course", result["series_id"])
        self.assertEqual("Audio Course", result["title"])
        self.assertEqual([{"id": "lesson-1", "title": "lesson-1", "source_type": "audio"}], result["videos"])

    async def test_add_local_series_videos_sends_file_paths_to_path_import_api(self) -> None:
        seen_request: dict[str, str] = {}

        async def handler(request: httpx.Request) -> httpx.Response:
            body = request.read().decode("utf-8", errors="replace")
            seen_request["path"] = request.url.raw_path.decode("ascii")
            seen_request["content_type"] = request.headers["content-type"]
            seen_request["body"] = body
            return httpx.Response(
                200,
                json=[{"id": "clip", "title": "clip", "source_type": "video"}],
            )

        with tempfile.TemporaryDirectory() as temp_dir:
            media_path = Path(temp_dir) / "clip.mp4"
            media_path.write_bytes(b"video")
            client = VideoSeriesBackendClient(transport=httpx.MockTransport(handler))

            result = await client.add_local_series_videos(series_id="agent/a", file_paths=[str(media_path)])

        self.assertEqual("/api/import/local/series/agent%2Fa/from-paths", seen_request["path"])
        self.assertIn("application/json", seen_request["content_type"])
        self.assertIn("clip.mp4", seen_request["body"])
        self.assertEqual("agent/a", result["series_id"])
        self.assertEqual(1, result["added_count"])
        self.assertEqual([{"id": "clip", "title": "clip", "source_type": "video"}], result["videos"])

    async def test_import_local_series_rejects_missing_local_files_before_upload(self) -> None:
        client = VideoSeriesBackendClient(transport=httpx.MockTransport(lambda request: httpx.Response(500)))

        with self.assertRaisesRegex(FileNotFoundError, "local media file not found"):
            await client.import_local_series(title="Missing", file_paths=["missing.mp3"])

    async def test_process_series_starts_background_agent_process(self) -> None:
        seen_requests: list[tuple[str, bytes]] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            seen_requests.append((request.url.raw_path.decode("ascii"), request.read()))
            return httpx.Response(
                200,
                json={
                    "series_id": "agent/a",
                    "run_id": "run-1",
                    "scope": "series",
                    "video_ids": [],
                    "status": "scheduled",
                },
            )

        client = VideoSeriesBackendClient(transport=httpx.MockTransport(handler))

        result = await client.process_series(series_id="agent/a", run_id="run-1")

        self.assertEqual("/api/agent/series/agent%2Fa/process", seen_requests[0][0])
        self.assertEqual("scheduled", result["status"])
        self.assertEqual("run-1", result["run_id"])

    async def test_export_series_returns_markdown_for_each_video(self) -> None:
        async def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/api/videos":
                return httpx.Response(
                    200,
                    json={
                        "workspace": {"id": "workspace", "title": "Workspace"},
                        "series": [
                            {
                                "id": "agent-transformer",
                                "title": "Transformer 入门",
                                "is_linked": True,
                                "is_agent_managed": True,
                                "source_url": "",
                                "videos": [
                                    {"id": "BV1", "title": "One", "processed": True, "is_linked": True},
                                    {"id": "BV2", "title": "Two", "processed": False, "is_linked": True},
                                ],
                            }
                        ],
                    },
                )
            if request.url.path == "/api/videos/agent-transformer/BV1/exports/mixed.md":
                return httpx.Response(200, text="# One\n")
            if request.url.path == "/api/videos/agent-transformer/BV2/exports/mixed.md":
                return httpx.Response(404, json={"detail": "summary not found"})
            return httpx.Response(404, json={"detail": "not found"})

        client = VideoSeriesBackendClient(transport=httpx.MockTransport(handler))

        result = await client.export_series(series_id="agent-transformer", kind="mixed")

        self.assertEqual(1, result["exported_count"])
        self.assertEqual(1, result["failed_count"])
        self.assertEqual("exported", result["items"][0]["status"])
        self.assertEqual("# One\n", result["items"][0]["markdown"])
        self.assertEqual("missing", result["items"][1]["status"])

    async def test_export_series_reads_video_markdowns_from_the_batch_endpoint(self) -> None:
        seen: list[str] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request.url.path)
            if request.url.path == "/api/videos":
                return httpx.Response(200, json={"series": [{
                    "id": "agent-transformer", "title": "Transformer 入门",
                    "videos": [
                        {"id": "BV1", "title": "One", "processed": True},
                        {"id": "BV2", "title": "Two", "processed": True},
                    ],
                }]})
            if request.url.path == "/api/series/agent-transformer/exports/mixed/markdown":
                return httpx.Response(200, json={"items": [
                    {"video_id": "BV1", "title": "One", "status": "exported", "markdown": "# One\n"},
                    {"video_id": "BV2", "title": "Two", "status": "missing",
                     "error": "summary not found for video 'agent-transformer/BV2'"},
                ]})
            return httpx.Response(404, json={"detail": "not found"})

        client = VideoSeriesBackendClient(transport=httpx.MockTransport(handler))

        result = await client.export_series(series_id="agent-transformer", kind="mixed")

        self.assertEqual(1, seen.count("/api/series/agent-transformer/exports/mixed/markdown"))
        self.assertFalse(any(path.endswith("/exports/mixed.md") for path in seen))
        self.assertEqual(1, result["exported_count"])
        self.assertEqual(1, result["failed_count"])
        self.assertEqual("exported", result["items"][0]["status"])
        self.assertEqual("# One\n", result["items"][0]["markdown"])
        self.assertEqual("missing", result["items"][1]["status"])
        self.assertIn("summary not found", result["items"][1]["error"])

    async def test_export_series_chunks_selected_video_ids_for_the_batch_endpoint(self) -> None:
        seen_queries: list[str] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/api/videos":
                return httpx.Response(200, json={"series": [{
                    "id": "agent-transformer", "title": "Transformer 入门",
                    "videos": [
                        {"id": "BV1", "title": "One", "processed": True},
                        {"id": "BV2", "title": "Two", "processed": True},
                        {"id": "BV3", "title": "Three", "processed": True},
                    ],
                }]})
            if request.url.path == "/api/series/agent-transformer/exports/mixed/markdown":
                # 后端导出路由把 video_ids 声明为逗号串；重复 query 参数只会留下最后一个 id。
                video_ids = request.url.params["video_ids"].split(",")
                seen_queries.append(request.url.params["video_ids"])
                return httpx.Response(200, json={"items": [
                    {"video_id": video_id, "title": video_id, "status": "exported", "markdown": f"# {video_id}\n"}
                    for video_id in video_ids
                ]})
            return httpx.Response(404, json={"detail": "not found"})

        client = VideoSeriesBackendClient(transport=httpx.MockTransport(handler))

        with unittest.mock.patch.object(video_series_client_module, "EXPORT_VIDEO_BATCH_SIZE", 2):
            result = await client.export_series(series_id="agent-transformer", kind="mixed",
                                                video_ids=["BV1", "BV2", "BV3"])

        self.assertEqual(["BV1,BV2", "BV3"], seen_queries)
        self.assertEqual(3, result["exported_count"])
        self.assertEqual(["BV1", "BV2", "BV3"], [item["video_id"] for item in result["items"]])

    async def test_export_series_falls_back_when_the_batch_endpoint_is_missing(self) -> None:
        seen: list[str] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request.url.path)
            if request.url.path == "/api/videos":
                return httpx.Response(200, json={"series": [{
                    "id": "agent-transformer", "title": "Transformer 入门",
                    "videos": [{"id": "BV1", "title": "One", "processed": True}],
                }]})
            if request.url.path == "/api/videos/agent-transformer/BV1/exports/mixed.md":
                return httpx.Response(200, text="# One\n")
            if request.url.path == "/api/series/agent-transformer/exports/mixed/markdown":
                return httpx.Response(404, json={"detail": "not found"})
            return httpx.Response(404, json={"detail": "not found"})

        client = VideoSeriesBackendClient(transport=httpx.MockTransport(handler))

        result = await client.export_series(series_id="agent-transformer", kind="mixed")

        self.assertEqual(1, seen.count("/api/series/agent-transformer/exports/mixed/markdown"))
        self.assertEqual(1, seen.count("/api/videos/agent-transformer/BV1/exports/mixed.md"))
        self.assertEqual(1, result["exported_count"])
        self.assertEqual("# One\n", result["items"][0]["markdown"])

    async def test_export_series_propagates_server_errors_from_the_batch_endpoint(self) -> None:
        seen: list[str] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request.url.path)
            if request.url.path == "/api/videos":
                return httpx.Response(200, json={"series": [{
                    "id": "agent-transformer", "title": "Transformer 入门",
                    "videos": [{"id": "BV1", "title": "One", "processed": True}],
                }]})
            if request.url.path == "/api/series/agent-transformer/exports/mixed/markdown":
                return httpx.Response(500, json={"detail": "boom"})
            return httpx.Response(404, json={"detail": "not found"})

        client = VideoSeriesBackendClient(transport=httpx.MockTransport(handler))
        with self.assertRaises(BackendApiError):
            await client.export_series(series_id="agent-transformer", kind="mixed")

        self.assertNotIn("/api/videos/agent-transformer/BV1/exports/mixed.md", seen)

    async def test_export_series_writes_large_markdown_to_mcp_resource(self) -> None:
        large_markdown = "# One\n\n" + ("0123456789" * 700)

        async def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/api/videos":
                return httpx.Response(
                    200,
                    json={
                        "series": [
                            {
                                "id": "agent-transformer",
                                "title": "Transformer 入门",
                                "videos": [{"id": "BV1", "title": "One", "processed": True, "is_linked": True}],
                            }
                        ],
                    },
                )
            if request.url.path == "/api/videos/agent-transformer/BV1/exports/mixed.md":
                return httpx.Response(200, text=large_markdown)
            return httpx.Response(404, json={"detail": "not found"})

        with tempfile.TemporaryDirectory() as temp_dir:
            client = VideoSeriesBackendClient(
                transport=httpx.MockTransport(handler),
                export_root=Path(temp_dir),
            )

            result = await client.export_series(series_id="agent-transformer", kind="mixed")

            self.assertEqual("resource", result["delivery"])
            self.assertEqual(1, result["exported_count"])
            self.assertGreater(result["markdown_chars"], result["inline_limit_chars"])
            self.assertTrue(result["truncated"])
            self.assertIn("preview", result)
            self.assertLessEqual(len(result["preview"]), result["preview_chars"])
            self.assertTrue(result["resource_uri"].startswith("vsummary://exports/"))
            self.assertEqual("resource_link", result["resource_link"]["type"])
            self.assertEqual(result["resource_uri"], result["resource_link"]["uri"])
            self.assertNotIn("markdown", result["items"][0])

            export_path = Path(result["output_path"])
            self.assertTrue(export_path.is_file())
            exported = client.read_export_resource(result["resource_date"], result["filename"])
            self.assertIn("# Fluex export: agent-transformer", exported)
            self.assertIn("<!-- video_id: BV1 -->", exported)
            self.assertIn(large_markdown, exported)

    async def test_export_series_force_file_writes_short_markdown_to_mcp_resource(self) -> None:
        async def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/api/videos":
                return httpx.Response(
                    200,
                    json={
                        "series": [
                            {
                                "id": "agent-transformer",
                                "title": "Transformer 入门",
                                "videos": [{"id": "BV1", "title": "One", "processed": True, "is_linked": True}],
                            }
                        ],
                    },
                )
            if request.url.path == "/api/videos/agent-transformer/BV1/exports/mixed.md":
                return httpx.Response(200, text="# One\n")
            return httpx.Response(404, json={"detail": "not found"})

        with tempfile.TemporaryDirectory() as temp_dir:
            client = VideoSeriesBackendClient(
                transport=httpx.MockTransport(handler),
                export_root=Path(temp_dir),
            )

            result = await client.export_series(series_id="agent-transformer", kind="mixed", force_file=True)

            self.assertEqual("resource", result["delivery"])
            self.assertEqual(1, result["exported_count"])
            self.assertFalse(result["truncated"])
            self.assertTrue(result["resource_uri"].startswith("vsummary://exports/"))
            self.assertNotIn("markdown", result["items"][0])
            self.assertEqual(len("# One\n"), result["items"][0]["markdown_chars"])
            self.assertTrue(Path(result["output_path"]).is_file())

    async def test_export_series_output_path_writes_short_markdown_to_requested_file(self) -> None:
        async def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/api/videos":
                return httpx.Response(
                    200,
                    json={
                        "series": [
                            {
                                "id": "agent-transformer",
                                "title": "Transformer 入门",
                                "videos": [{"id": "BV1", "title": "One", "processed": True, "is_linked": True}],
                            }
                        ],
                    },
                )
            if request.url.path == "/api/videos/agent-transformer/BV1/exports/mixed.md":
                return httpx.Response(200, text="# One\n")
            return httpx.Response(404, json={"detail": "not found"})

        with tempfile.TemporaryDirectory() as temp_dir:
            requested_path = Path(temp_dir) / "requested.md"
            client = VideoSeriesBackendClient(
                transport=httpx.MockTransport(handler),
                export_root=Path(temp_dir) / "exports",
            )

            result = await client.export_series(
                series_id="agent-transformer",
                kind="mixed",
                output_path=str(requested_path),
            )

            self.assertEqual("file", result["delivery"])
            self.assertTrue(Path(result["output_path"]).samefile(requested_path))
            self.assertEqual("", result["resource_uri"])
            self.assertNotIn("resource_link", result)
            self.assertTrue(requested_path.is_file())
            self.assertIn("# Fluex export: agent-transformer", requested_path.read_text(encoding="utf-8"))

    async def test_delete_series_uses_existing_backend_delete_api(self) -> None:
        seen_paths: list[str] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            seen_paths.append(request.url.raw_path.decode("ascii"))
            return httpx.Response(200, json={"status": "deleted", "series_id": "agent/a"})

        client = VideoSeriesBackendClient(transport=httpx.MockTransport(handler))

        result = await client.delete_series("agent/a")

        self.assertEqual(["/api/series/agent%2Fa"], seen_paths)
        self.assertEqual({"status": "deleted", "series_id": "agent/a"}, result)


    async def test_get_series_status_reads_all_video_statuses_in_one_batch_request(self) -> None:
        seen: list[tuple[str, str]] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            seen.append((request.url.path, request.url.query.decode("ascii")))
            if request.url.path == "/api/videos":
                return httpx.Response(200, json={"series": [{
                    "id": "agent-1", "title": "Series",
                    "videos": [{"id": "BV1", "title": "One", "processed": False},
                               {"id": "BV2", "title": "Two", "processed": True}],
                }]})
            if request.url.path == "/api/series/agent-1/generate/status":
                return httpx.Response(200, json={"task_id": "series/agent-1", "snapshot": {"status": "idle"}})
            if request.url.path == "/api/series/agent-1/generate/video-statuses":
                return httpx.Response(200, json={"items": [
                    {"video_id": "BV1", "task_id": "agent-1/BV1", "job_id": "job-1",
                     "snapshot": {"status": "running", "stage": "summarize", "progress": 40.0}},
                    {"video_id": "BV2", "task_id": "agent-1/BV2", "snapshot": {"status": "idle"}},
                ]})
            return httpx.Response(404, json={"detail": "not found"})

        client = VideoSeriesBackendClient(transport=httpx.MockTransport(handler))

        result = await client.get_series_status("agent-1")

        # 单系列端点不存在（mock 返回 404）时回退到库列表扫描，再接批量状态查询。
        self.assertEqual([path for path, _query in seen], ["/api/series/agent-1", "/api/videos",
            "/api/series/agent-1/generate/status", "/api/series/agent-1/generate/video-statuses"])
        self.assertIn("video_ids=BV1", seen[3][1])
        self.assertIn("video_ids=BV2", seen[3][1])
        self.assertEqual([item["id"] for item in result["videos"]], ["BV1", "BV2"])
        self.assertEqual(result["videos"][0]["generation"]["status"], "running")
        self.assertEqual(result["videos"][0]["generation"]["progress"], 40.0)
        self.assertFalse(result["videos"][0]["processed"])
        self.assertTrue(result["videos"][1]["processed"])

    async def test_get_series_status_falls_back_to_per_video_reads_without_the_batch_route(self) -> None:
        seen: list[str] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request.url.path)
            if request.url.path == "/api/videos":
                return httpx.Response(200, json={"series": [{
                    "id": "agent-1", "title": "Series",
                    "videos": [{"id": "BV1", "title": "One", "processed": False}],
                }]})
            if request.url.path == "/api/series/agent-1/generate/status":
                return httpx.Response(200, json={"snapshot": {"status": "idle"}})
            if request.url.path == "/api/videos/agent-1/BV1/generate/status":
                return httpx.Response(200, json={"task_id": "agent-1/BV1", "job_id": "job-1",
                    "snapshot": {"status": "queued", "progress": 0.0}})
            return httpx.Response(404, json={"detail": "not found"})

        client = VideoSeriesBackendClient(transport=httpx.MockTransport(handler))

        result = await client.get_series_status("agent-1")

        self.assertEqual(seen, ["/api/series/agent-1", "/api/videos", "/api/series/agent-1/generate/status",
            "/api/series/agent-1/generate/video-statuses", "/api/videos/agent-1/BV1/generate/status"])
        self.assertEqual(result["videos"][0]["generation"]["status"], "queued")

    async def test_get_series_status_reads_the_single_series_endpoint(self) -> None:
        seen_paths: list[str] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            seen_paths.append(request.url.path)
            if request.url.path == "/api/series/agent-1":
                return httpx.Response(200, json={
                    "id": "agent-1", "title": "Series",
                    "videos": [{"id": "BV1", "title": "One", "processed": True}],
                    "is_linked": False, "is_agent_managed": True, "source_url": "", "kind": "standard",
                })
            if request.url.path == "/api/series/agent-1/generate/status":
                return httpx.Response(200, json={"task_id": "series/agent-1", "snapshot": {"status": "idle"}})
            if request.url.path == "/api/series/agent-1/generate/video-statuses":
                return httpx.Response(200, json={"items": [
                    {"video_id": "BV1", "task_id": "agent-1/BV1", "job_id": "job-1",
                     "snapshot": {"status": "running", "progress": 40.0}},
                ]})
            return httpx.Response(404, json={"detail": "not found"})

        client = VideoSeriesBackendClient(transport=httpx.MockTransport(handler))

        result = await client.get_series_status("agent-1")

        # 单系列端点可用时不再加载整个视频库。
        self.assertNotIn("/api/videos", seen_paths)
        self.assertEqual(seen_paths[0], "/api/series/agent-1")
        self.assertEqual(result["title"], "Series")
        self.assertTrue(result["is_agent_managed"])
        self.assertEqual(result["videos"][0]["generation"]["status"], "running")

    async def test_get_series_status_reads_videos_missing_from_the_batch_response(self) -> None:
        seen: list[str] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request.url.path)
            if request.url.path == "/api/videos":
                return httpx.Response(200, json={"series": [{
                    "id": "agent-1", "title": "Series",
                    "videos": [{"id": "BV1", "title": "One", "processed": False},
                               {"id": "BV2", "title": "Two", "processed": False}],
                }]})
            if request.url.path == "/api/series/agent-1/generate/status":
                return httpx.Response(200, json={"snapshot": {"status": "idle"}})
            if request.url.path == "/api/series/agent-1/generate/video-statuses":
                return httpx.Response(200, json={"items": [
                    {"video_id": "BV1", "task_id": "agent-1/BV1", "snapshot": {"status": "idle"}}]})
            if request.url.path == "/api/videos/agent-1/BV2/generate/status":
                return httpx.Response(200, json={"snapshot": {"status": "running", "progress": 10.0}})
            return httpx.Response(404, json={"detail": "not found"})

        client = VideoSeriesBackendClient(transport=httpx.MockTransport(handler))

        result = await client.get_series_status("agent-1")

        self.assertIn("/api/videos/agent-1/BV2/generate/status", seen)
        self.assertNotIn("/api/videos/agent-1/BV1/generate/status", seen)
        self.assertEqual(result["videos"][1]["generation"]["status"], "running")

    async def test_get_series_status_splits_large_batch_queries_into_chunks(self) -> None:
        seen_queries: list[str] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/api/videos":
                return httpx.Response(200, json={"series": [{
                    "id": "agent-1", "title": "Series",
                    "videos": [{"id": "BV1", "title": "One", "processed": False},
                               {"id": "BV2", "title": "Two", "processed": False},
                               {"id": "BV3", "title": "Three", "processed": False}],
                }]})
            if request.url.path == "/api/series/agent-1/generate/status":
                return httpx.Response(200, json={"task_id": "series/agent-1", "snapshot": {"status": "idle"}})
            if request.url.path == "/api/series/agent-1/generate/video-statuses":
                query = request.url.query.decode("ascii")
                seen_queries.append(query)
                requested = [value for key, value in request.url.params.multi_items() if key == "video_ids"]
                return httpx.Response(200, json={"items": [
                    {"video_id": video_id, "task_id": f"agent-1/{video_id}", "snapshot": {"status": "idle"}}
                    for video_id in requested
                ]})
            return httpx.Response(404, json={"detail": "not found"})

        client = VideoSeriesBackendClient(transport=httpx.MockTransport(handler))
        with unittest.mock.patch.object(video_series_client_module, "STATUS_VIDEO_BATCH_SIZE", 2):
            result = await client.get_series_status("agent-1")

        # 100 个 ULID 级 ID 的单个 GET query 可能超过服务器请求行上限，按块发送；
        # 小批量仍是一次请求，条目覆盖全部视频。
        self.assertEqual(len(seen_queries), 2)
        self.assertIn("video_ids=BV1", seen_queries[0])
        self.assertIn("video_ids=BV2", seen_queries[0])
        self.assertNotIn("video_ids=BV3", seen_queries[0])
        self.assertIn("video_ids=BV3", seen_queries[1])
        self.assertEqual([item["generation"]["status"] for item in result["videos"]], ["idle", "idle", "idle"])

    async def test_get_series_status_falls_back_when_the_single_series_route_rejects_get(self) -> None:
        seen: list[str] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request.url.path)
            if request.url.path == "/api/series/agent-1":
                # 旧后端该路径只注册了 DELETE/PATCH，GET 返回 405。
                return httpx.Response(405, json={"detail": "method not allowed"})
            if request.url.path == "/api/videos":
                return httpx.Response(200, json={"series": [{
                    "id": "agent-1", "title": "Series",
                    "videos": [{"id": "BV1", "title": "One", "processed": True}],
                }]})
            if request.url.path == "/api/series/agent-1/generate/status":
                return httpx.Response(200, json={"snapshot": {"status": "idle"}})
            if request.url.path == "/api/series/agent-1/generate/video-statuses":
                return httpx.Response(200, json={"items": [
                    {"video_id": "BV1", "task_id": "agent-1/BV1", "snapshot": {"status": "idle"}}]})
            return httpx.Response(404, json={"detail": "not found"})

        client = VideoSeriesBackendClient(transport=httpx.MockTransport(handler))

        result = await client.get_series_status("agent-1")

        self.assertEqual(seen, ["/api/series/agent-1", "/api/videos",
            "/api/series/agent-1/generate/status", "/api/series/agent-1/generate/video-statuses"])
        self.assertEqual(result["title"], "Series")
        self.assertTrue(result["videos"][0]["processed"])

    async def test_get_series_status_propagates_server_errors_from_the_single_series_route(self) -> None:
        seen: list[str] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request.url.path)
            if request.url.path == "/api/series/agent-1":
                return httpx.Response(500, json={"detail": "boom"})
            return httpx.Response(404, json={"detail": "not found"})

        client = VideoSeriesBackendClient(transport=httpx.MockTransport(handler))
        with self.assertRaises(BackendApiError):
            await client.get_series_status("agent-1")

        self.assertNotIn("/api/videos", seen)

    async def test_get_series_status_keeps_earlier_chunks_when_a_later_chunk_is_missing(self) -> None:
        seen_queries: list[str] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            if request.url.path == "/api/series/agent-1":
                return httpx.Response(200, json={"id": "agent-1", "title": "Series", "videos": [
                    {"id": "BV1", "title": "One", "processed": False},
                    {"id": "BV2", "title": "Two", "processed": False},
                    {"id": "BV3", "title": "Three", "processed": False},
                ]})
            if request.url.path == "/api/series/agent-1/generate/status":
                return httpx.Response(200, json={"snapshot": {"status": "idle"}})
            if request.url.path == "/api/series/agent-1/generate/video-statuses":
                query = request.url.query.decode("ascii")
                seen_queries.append(query)
                if "video_ids=BV1" in query:
                    return httpx.Response(200, json={"items": [
                        {"video_id": "BV1", "task_id": "agent-1/BV1", "snapshot": {"status": "running"}},
                    ]})
                return httpx.Response(404, json={"detail": "not found"})
            if request.url.path.startswith("/api/videos/agent-1/"):
                return httpx.Response(200, json={"snapshot": {"status": "queued"}})
            return httpx.Response(404, json={"detail": "not found"})

        client = VideoSeriesBackendClient(transport=httpx.MockTransport(handler))
        with unittest.mock.patch.object(video_series_client_module, "STATUS_VIDEO_BATCH_SIZE", 1):
            result = await client.get_series_status("agent-1")

        # 后一块 404 只让未取到的视频逐项回退，之前块已取回的状态保持不变。
        self.assertEqual(len(seen_queries), 2)
        self.assertEqual([item["generation"]["status"] for item in result["videos"]],
                         ["running", "queued", "queued"])

    async def test_get_series_status_propagates_non_404_batch_errors(self) -> None:
        seen_paths: list[str] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            seen_paths.append(request.url.path)
            if request.url.path == "/api/videos":
                return httpx.Response(200, json={"series": [{
                    "id": "agent-1", "title": "Series",
                    "videos": [{"id": "BV1", "title": "One", "processed": False}],
                }]})
            if request.url.path == "/api/series/agent-1/generate/status":
                return httpx.Response(200, json={"task_id": "series/agent-1", "snapshot": {"status": "idle"}})
            if request.url.path == "/api/series/agent-1/generate/video-statuses":
                return httpx.Response(500, json={"detail": "boom"})
            return httpx.Response(404, json={"detail": "not found"})

        client = VideoSeriesBackendClient(transport=httpx.MockTransport(handler))
        with self.assertRaises(BackendApiError):
            await client.get_series_status("agent-1")

        self.assertNotIn("/api/videos/agent-1/BV1/generate/status", seen_paths)


class VideoSeriesStatusAggregationTests(unittest.TestCase):
    def test_overall_status_does_not_report_completed_while_videos_are_still_running(self) -> None:
        status = _overall_status(
            {"snapshot": {"status": "completed"}},
            [
                {
                    "processed": False,
                    "generation": {"status": "running"},
                }
            ],
        )

        self.assertEqual("processing", status)

    def test_overall_status_reports_completed_only_when_all_videos_are_processed(self) -> None:
        status = _overall_status(
            {"snapshot": {"status": "completed"}},
            [
                {
                    "processed": True,
                    "generation": {"status": "completed"},
                }
            ],
        )

        self.assertEqual("completed", status)


if __name__ == "__main__":
    unittest.main()
