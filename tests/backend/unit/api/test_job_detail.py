from tests._job_fixtures import job_snapshot

import pytest
from fastapi import HTTPException

from backend.api.routes.jobs import get_job
from backend.core.context import WorkspaceContext


CONTEXT = WorkspaceContext("workspace-1", "actor-1", "request-1")


def test_job_detail_reads_series_batch_children_with_the_parent_once():
    parent = job_snapshot(id="parent", resource_type="series", resource_id="series-1",
        operation="generate_series_batch", status="queued")
    children = [job_snapshot(id="child-1", status="succeeded"),
                job_snapshot(id="child-2", status="running")]
    class Repository:
        def get_with_children(self, job_id, *, workspace_id):
            assert (job_id, workspace_id) == ("parent", "workspace-1")
            return parent, children
        def get(self, *args, **kwargs):
            raise AssertionError("job detail should read parent and children together")
        def children(self, *args, **kwargs):
            raise AssertionError("job detail should read parent and children together")
    payload = get_job("parent", Repository(), CONTEXT)
    assert payload["job_id"] == "parent"
    assert [child["job_id"] for child in payload["children"]] == ["child-1", "child-2"]
    assert payload["dispatch_complete"] is False
    assert payload["batch_complete"] is False


def test_job_detail_marks_a_finished_batch_complete():
    parent = job_snapshot(id="parent", resource_type="series", resource_id="series-1",
        operation="generate_series_batch", status="succeeded")
    children = [job_snapshot(id="child-1", status="succeeded")]
    class Repository:
        def get_with_children(self, job_id, *, workspace_id):
            return parent, children
    payload = get_job("parent", Repository(), CONTEXT)
    assert payload["dispatch_complete"] is True
    assert payload["batch_complete"] is True


def test_job_detail_ignores_children_for_a_video_job():
    parent = job_snapshot(id="job", operation="generate_summary", status="running")
    class Repository:
        def get_with_children(self, job_id, *, workspace_id):
            return parent, [job_snapshot(id="unexpected")]
    payload = get_job("job", Repository(), CONTEXT)
    assert "children" not in payload
    assert "batch_complete" not in payload


def test_job_detail_returns_404_when_the_combined_read_finds_nothing():
    class Repository:
        def get_with_children(self, job_id, *, workspace_id):
            return None, []
    with pytest.raises(HTTPException) as error:
        get_job("missing", Repository(), CONTEXT)
    assert error.value.status_code == 404
