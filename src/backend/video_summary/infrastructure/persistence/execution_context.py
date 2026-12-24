"""Lease context propagated into synchronous persistence and model calls."""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING
from dataclasses import dataclass, field

from sqlalchemy import func, select

from backend.video_summary.infrastructure.persistence.models import Job, Video

if TYPE_CHECKING:
    from backend.video_summary.infrastructure.persistence.job_repository import (
        ClaimedJob,
    )


class JobLeaseLostError(RuntimeError):
    """A stale worker may not mutate authoritative data."""


class ContentVersionConflictError(ValueError):
    """Generation input was edited before the candidate could be saved."""


# Batch dispatchers only enqueue independent child jobs whose purpose is to update
# those videos' content_version; pinning child input versions on the parent batch
# causes a race where an early child finishing kills the parent mid-dispatch.
_NON_CONTENT_DISPATCH_OPERATIONS = frozenset({"generate_series_batch"})


@dataclass
class ExecutionScope:
    claim: ClaimedJob
    input_versions: dict[str, int] = field(default_factory=dict)
    track_versions: bool = True


_claim: ContextVar[ExecutionScope | None] = ContextVar("execution_claim", default=None)


@contextmanager
def bind_execution_claim(claim: ClaimedJob):
    track_versions = getattr(claim, "operation", None) not in _NON_CONTENT_DISPATCH_OPERATIONS
    token = _claim.set(ExecutionScope(claim, track_versions=track_versions))
    try:
        yield
    finally:
        _claim.reset(token)


def current_execution_claim():
    scope = _claim.get()
    return scope.claim if scope is not None else None


def observe_video_version(video_id: str, version: int, *, published: bool = False):
    scope = _claim.get()
    if scope is not None and scope.track_versions:
        if published:
            scope.input_versions[video_id] = version
        else:
            scope.input_versions.setdefault(video_id, version)


def require_execution_lease(session, workspace_id: str) -> None:
    scope = _claim.get()
    if scope is None:
        return
    claim = scope.claim
    # 加锁读取任务行时一并取回数据库时钟，租约校验不再单独查询 now()。
    row = session.execute(
        select(Job, func.now()).where(Job.id == claim.id).with_for_update()
    ).first()
    job, now = (row[0], row[1]) if row is not None else (None, None)
    if (
        job is None
        or claim.workspace_id != workspace_id
        or job.workspace_id != workspace_id
        or (
            job.status != "running"
            or job.cancel_requested_at is not None
            or job.claimed_by != claim.worker_id
            or job.lease_token != claim.lease_token
            or job.lease_expires_at is None
            or job.lease_expires_at <= now
        )
    ):
        raise JobLeaseLostError("Worker no longer owns an active execution lease.")
    # 一次 IN 加锁取回全部待校验版本：系列级任务会观测到其读取过的每个视频，
    # 逐视频 SELECT FOR UPDATE 会让每次写入的校验查询数随视频数线性增长。
    # InnoDB 按主键序加锁，与逐行 sorted() 的加锁顺序一致；缺失行按内容变更处理。
    if not scope.input_versions:
        return
    rows = session.execute(
        select(Video.id, Video.content_version)
        .where(Video.id.in_(sorted(scope.input_versions)))
        .with_for_update()
    ).all()
    actual_versions = {row[0]: row[1] for row in rows}
    if len(actual_versions) != len(scope.input_versions) or any(
        actual_versions[video_id] != expected
        for video_id, expected in scope.input_versions.items()
    ):
        raise ContentVersionConflictError(
            "Source content changed during generation; stale output cannot be published."
        )
