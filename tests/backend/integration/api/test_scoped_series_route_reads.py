from types import SimpleNamespace

from fastapi.testclient import TestClient

from backend.local.http.app import create_app
from backend.video_summary.infrastructure.persistence.control_plane_repository import SubmittedJob
from backend.video_summary.library.models import LibrarySeriesDTO, LibraryVideoCardDTO
from tests._api_fixtures import make_api_container, make_workspace_services


class _ForbiddenLibrary:
    """Fails the test if a series-scoped route still loads the whole library."""

    def run(self):
        raise AssertionError("series-scoped route must not load the whole library")


class _SubmitOnlyJobRepository:
    def __init__(self) -> None:
        self.submissions: list[dict[str, object]] = []

    def submit(self, **kwargs):
        self.submissions.append(kwargs)
        return SubmittedJob(id=f"job-{len(self.submissions)}", created=True, status="queued")

    def active_for_resource(self, **_kwargs):
        return None

    def active_for_resources(self, **_kwargs):
        return set()


def _series() -> LibrarySeriesDTO:
    return LibrarySeriesDTO(
        id="series-1",
        title="Series 1",
        videos=[
            LibraryVideoCardDTO(
                id="video-1", title="Video 1", source_name="video-1.mp4",
                processed=False, status="pending",
            ),
            LibraryVideoCardDTO(
                id="video-2", title="Video 2", source_name="video-2.mp4",
                processed=False, status="pending",
            ),
        ],
    )


def _client(workspace) -> tuple[TestClient, _SubmitOnlyJobRepository]:
    services = make_workspace_services(
        list_video_library=_ForbiddenLibrary(),
        linked_series_workspace=workspace,
    )
    repository = _SubmitOnlyJobRepository()
    container = make_api_container(services=services, job_repository=repository)
    return TestClient(create_app(container)), repository


def test_series_detail_reads_only_the_requested_series():
    series = _series()
    client, _repository = _client(SimpleNamespace(
        get_series=lambda series_id: series if series_id == series.id else None,
    ))

    response = client.get("/api/series/series-1")

    # 单系列端点只读目标系列；整库列表在 _client 里被替换为一调用即失败的替身。
    assert response.status_code == 200
    payload = response.json()
    assert payload["id"] == "series-1"
    assert [video["id"] for video in payload["videos"]] == ["video-1", "video-2"]
    assert payload["is_linked"] is False
    assert payload["kind"] == "standard"

    missing = client.get("/api/series/missing")

    assert missing.status_code == 404


def test_series_generate_preflight_uses_the_scoped_series_read():
    series = _series()
    workspace = SimpleNamespace(
        get_series=lambda series_id: series if series_id == series.id else None,
    )
    client, repository = _client(workspace)

    response = client.post("/api/series/series-1/generate", json={"processing_mode": "summary"})

    assert response.status_code == 202
    assert response.json()["job_id"] == "job-1"
    assert [submission["resource_id"] for submission in repository.submissions] == ["series-1"]


def test_agent_series_process_reads_the_series_once_and_validates_videos_from_it():
    series = _series()
    lookups: list[str] = []

    def get_series(series_id: str):
        lookups.append(series_id)
        return series if series_id == series.id else None

    client, repository = _client(SimpleNamespace(get_series=get_series))

    response = client.post(
        "/api/agent/series/series-1/process",
        json={"video_ids": ["video-1", "video-2"]},
    )

    assert response.status_code == 200
    assert lookups == ["series-1"]
    assert [submission["resource_id"] for submission in repository.submissions] == ["video-1", "video-2"]

    missing = client.post("/api/agent/series/series-1/process", json={"video_ids": ["missing"]})

    assert missing.status_code == 404
    assert len(repository.submissions) == 2
