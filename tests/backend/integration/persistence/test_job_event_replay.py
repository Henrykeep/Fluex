from sqlalchemy import event

from backend.core.ids import new_ulid
from backend.video_summary.infrastructure.persistence.control_plane_repository import SqlControlPlaneRepository
from backend.video_summary.infrastructure.persistence.job_repository import SqlJobRepository


def test_completed_job_replays_running_steps_before_its_terminal_event(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    repository = SqlJobRepository(mysql_sessions)
    operation = "test_progress_replay"
    submitted = repository.submit(
        workspace_id=workspace.workspace_id, resource_type="video", resource_id=video_id,
        operation=operation, request_payload={"series_id": series_id}, active_key=f"replay:{video_id}",
        idempotency_scope_id=None, idempotency_key=None,
    )
    claim = repository.claim(worker_id="replay-test", lease_seconds=60, operations=frozenset({operation}))
    assert claim.id == submitted.id
    repository.append_progress(claim, stage="sample_frames", progress=None, detail="Selecting pictures")
    repository.append_progress(claim, stage="understand_frames", progress=None, detail="Reading pictures")
    repository.succeed(claim, detail="Done")
    events = repository.events(claim.id, after_sequence=0, workspace_id=workspace.workspace_id)
    assert [event.stage for event in events] == ["queued", "claimed", "sample_frames", "understand_frames", "succeeded"]
    assert [event.status for event in events] == ["queued", "running", "running", "running", "succeeded"]


def test_events_for_jobs_groups_matching_histories_in_one_scoped_read(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    repository = SqlJobRepository(mysql_sessions)
    first = repository.submit(
        workspace_id=workspace.workspace_id, resource_type="video", resource_id=video_id,
        operation="test_batch_events_a", request_payload={"series_id": series_id},
        active_key=f"events-a:{video_id}", idempotency_scope_id=None, idempotency_key=None,
    )
    first_claim = repository.claim(worker_id="batch-events", lease_seconds=60,
        operations=frozenset({"test_batch_events_a"}))
    repository.append_progress(first_claim, stage="sample_frames", progress=10, detail="A")
    second = repository.submit(
        workspace_id=workspace.workspace_id, resource_type="video", resource_id=video_id,
        operation="test_batch_events_b", request_payload={"series_id": series_id},
        active_key=f"events-b:{video_id}", idempotency_scope_id=None, idempotency_key=None,
    )
    second_claim = repository.claim(worker_id="batch-events", lease_seconds=60,
        operations=frozenset({"test_batch_events_b"}))
    repository.append_progress(second_claim, stage="transcribe", progress=50, detail="B")

    grouped = repository.events_for_jobs([first.id, second.id], after_sequence=0,
        workspace_id=workspace.workspace_id)

    assert set(grouped) == {first.id, second.id}
    for job_id in (first.id, second.id):
        assert grouped[job_id] == repository.events(job_id, after_sequence=0,
            workspace_id=workspace.workspace_id)
    after = repository.events_for_jobs([first.id, second.id], after_sequence=2,
        workspace_id=workspace.workspace_id)
    assert after[first.id] == repository.events(first.id, after_sequence=2,
        workspace_id=workspace.workspace_id)

    other_workspace = SqlControlPlaneRepository(mysql_sessions).create_workspace(
        owner_scope_id=f"other-{new_ulid()}", title="Other")
    assert repository.events_for_jobs([first.id, second.id], after_sequence=0,
        workspace_id=other_workspace) == {}
    assert "missing" not in repository.events_for_jobs([first.id, "missing"], after_sequence=0,
        workspace_id=workspace.workspace_id)


def test_events_reads_the_job_and_history_in_one_statement(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    repository = SqlJobRepository(mysql_sessions)
    submitted = repository.submit(
        workspace_id=workspace.workspace_id, resource_type="video", resource_id=video_id,
        operation="test_single_events_read", request_payload={"series_id": series_id},
        active_key=f"single-events:{video_id}", idempotency_scope_id=None, idempotency_key=None,
    )
    claim = repository.claim(worker_id="single-events", lease_seconds=60,
        operations=frozenset({"test_single_events_read"}))
    repository.append_progress(claim, stage="transcribe", progress=40, detail="Working")
    statements = []
    def record(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)
    engine = mysql_sessions.kw["bind"]
    event.listen(engine, "before_cursor_execute", record)
    try:
        history = repository.events(submitted.id, after_sequence=1,
            workspace_id=workspace.workspace_id)
    finally:
        event.remove(engine, "before_cursor_execute", record)

    assert [item.stage for item in history] == ["claimed", "transcribe"]
    assert len([item for item in statements if item.lstrip().upper().startswith("SELECT")]) == 1
    assert repository.events("missing", after_sequence=0,
        workspace_id=workspace.workspace_id) == []
    other_workspace = SqlControlPlaneRepository(mysql_sessions).create_workspace(
        owner_scope_id=f"other-{new_ulid()}", title="Other")
    assert repository.events(submitted.id, after_sequence=0,
        workspace_id=other_workspace) == []


def test_events_with_status_matches_events_in_one_read(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    repository = SqlJobRepository(mysql_sessions)
    submitted = repository.submit(
        workspace_id=workspace.workspace_id, resource_type="video", resource_id=video_id,
        operation="test_status_events", request_payload={"series_id": series_id},
        active_key=f"status-events:{video_id}", idempotency_scope_id=None, idempotency_key=None,
    )
    claim = repository.claim(worker_id="status-events", lease_seconds=60,
        operations=frozenset({"test_status_events"}))
    repository.append_progress(claim, stage="transcribe", progress=40, detail="Working")

    status, events = repository.events_with_status(submitted.id, after_sequence=0,
        workspace_id=workspace.workspace_id)

    assert status == repository.get(submitted.id, workspace_id=workspace.workspace_id).status
    assert events == repository.events(submitted.id, after_sequence=0,
        workspace_id=workspace.workspace_id)
    status_after, events_after = repository.events_with_status(submitted.id, after_sequence=2,
        workspace_id=workspace.workspace_id)
    assert status_after == status
    assert events_after == repository.events(submitted.id, after_sequence=2,
        workspace_id=workspace.workspace_id)

    other_workspace = SqlControlPlaneRepository(mysql_sessions).create_workspace(
        owner_scope_id=f"other-{new_ulid()}", title="Other")
    assert repository.events_with_status(submitted.id, after_sequence=0,
        workspace_id=other_workspace) is None
    assert repository.events_with_status("missing", after_sequence=0,
        workspace_id=workspace.workspace_id) is None
