import asyncio
from datetime import datetime, timezone
from unittest.mock import Mock

import pytest
from fastapi import HTTPException

from backend.api.routes.jobs import stream_job_events
from backend.core.context import WorkspaceContext
from backend.video_summary.infrastructure.persistence.job_repository import JobEventSnapshot


def _event(sequence: int, status: str, stage: str, progress: float | None) -> JobEventSnapshot:
    now = datetime.now(timezone.utc)
    return JobEventSnapshot(sequence=sequence, status=status, stage=stage, progress=progress,
                            detail=stage, occurred_at=now, started_at=now)


def _collect(repository):
    async def collect():
        response = await stream_job_events("job-1", repository, WorkspaceContext("workspace-1", "actor-1", "request-1"))
        return [chunk async for chunk in response.body_iterator]

    return asyncio.run(collect())


def test_stream_yields_completion_with_the_terminal_status_in_one_read():
    repository = Mock()
    repository.events_with_status.side_effect = [
        ("running", [_event(1, "running", "understand_frames", None)]),
        ("succeeded", [_event(2, "succeeded", "succeeded", 100)]),
    ]

    chunks = _collect(repository)

    assert len(chunks) == 2
    assert '"status": "succeeded"' in chunks[-1]
    assert repository.events_with_status.call_args_list[-1].kwargs["after_sequence"] == 1
    # 预检复用首帧快照，不再额外读一次 job。
    assert repository.get.call_count == 0


def test_stream_closes_without_chunks_when_a_terminal_status_is_already_at_the_cursor():
    repository = Mock()
    repository.events_with_status.return_value = ("succeeded", [])

    assert _collect(repository) == []
    assert repository.events_with_status.call_count == 1


def test_stream_stops_when_the_job_disappears_mid_stream():
    repository = Mock()
    repository.events_with_status.side_effect = [
        ("running", [_event(1, "running", "transcribe", 10)]),
        None,
    ]

    assert len(_collect(repository)) == 1


def test_stream_rejects_an_unknown_job_before_streaming():
    repository = Mock()
    repository.events_with_status.return_value = None

    with pytest.raises(HTTPException) as error:
        asyncio.run(stream_job_events("missing", repository,
            WorkspaceContext("workspace-1", "actor-1", "request-1")))

    assert error.value.status_code == 404
