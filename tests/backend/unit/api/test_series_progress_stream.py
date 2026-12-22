import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace as Item

from backend.api.routes.videos import stream_series_generation_progress


def test_series_progress_stream_reuses_the_precheck_snapshot_as_first_frame():
    now = datetime.now(timezone.utc)
    job = Item(id="job", resource_id="series", operation="generate_series_batch",
        status="succeeded", cancel_requested=False, failure_detail=None, started_at=now)
    class Repository:
        def __init__(self):
            self.gets = []
            self.children_queries = 0
            self.event_queries = 0
            self.history_queries = 0
        def get(self, job_id, *, workspace_id):
            self.gets.append(job_id)
            return job
        def children(self, *args, **kwargs):
            self.children_queries += 1
            return []
        def events_for_jobs(self, job_ids, **kwargs):
            self.event_queries += 1
            return {}
        def events(self, job_id, **kwargs):
            self.history_queries += 1
            return []
    repository = Repository()
    container = Item(workspace_id="workspace")

    async def run():
        response = await stream_series_generation_progress("series", container, repository, job_id="job")
        return [chunk async for chunk in response.body_iterator]

    chunks = asyncio.run(run())

    # 终态任务只推送一帧就关闭；预检读到的快照就是这一帧，不再重复查询。
    assert len(chunks) == 1
    assert '"status": "succeeded"' in chunks[0]
    assert repository.gets == ["job"]
    assert repository.children_queries == 1
    assert repository.history_queries == 1


def test_series_progress_stream_rereads_after_a_running_frame():
    now = datetime.now(timezone.utc)
    def job(status):
        return Item(id="job", resource_id="series", operation="generate_series_batch",
            status=status, cancel_requested=False, failure_detail=None, started_at=now)
    class Repository:
        def __init__(self):
            self.jobs = [job("running"), job("succeeded")]
            self.gets = []
        def get(self, job_id, *, workspace_id):
            self.gets.append(job_id)
            return self.jobs[min(len(self.gets) - 1, len(self.jobs) - 1)]
        def children(self, *args, **kwargs):
            return []
        def events(self, job_id, **kwargs):
            return []
    repository = Repository()
    container = Item(workspace_id="workspace")

    async def run():
        response = await stream_series_generation_progress("series", container, repository, job_id="job")
        return [chunk async for chunk in response.body_iterator]

    chunks = asyncio.run(run())

    # 非终态首帧之后仍会重新读取，把 running -> succeeded 的后续帧推给客户端。
    assert len(chunks) == 2
    assert '"status": "running"' in chunks[0]
    assert '"status": "succeeded"' in chunks[1]
    assert repository.gets == ["job", "job"]
