"""Workspace-scoped durable progress used by browser clients."""


def durable_status_batch(repository, *, workspace_id: str, resource_ids: list[str], operations: tuple[str, ...]):
    """一次返回多个资源各自的单资源状态快照；每个快照与 durable_status 的单资源分支逐字段一致。"""
    if not resource_ids:
        return {}
    loaded = repository.latest_for_resources_with_events(
        workspace_id=workspace_id, resource_ids=list(resource_ids), operations=operations)
    return {resource_id: (_status_payload(repository, job, (), histories, workspace_id=workspace_id)
                          if job is not None
                          else {"status": "idle", "progress": None, "detail": None, "job_id": None})
            for resource_id, (job, histories) in loaded.items()}


def durable_status(repository, *, workspace_id: str, resource_id: str, operations: tuple[str, ...], batch: bool = False, job_id: str | None = None):
    children = []
    histories = None
    if batch and job_id is not None:
        # 批量进度一次取回父任务、子任务与事件历史，避免同一轮询里两次查询。
        job, children, histories = repository.get_with_children_and_events(job_id, workspace_id=workspace_id)
    elif batch:
        # 批量进度（无 job_id）一次取回最新父任务、子任务与事件历史，轮询从 3 条 SELECT 降为 1 条。
        job, children, histories = repository.latest_for_resource_batch_with_events(
            workspace_id=workspace_id, resource_id=resource_id, operations=operations)
    elif job_id is not None:
        job = repository.get(job_id, workspace_id=workspace_id)
    else:
        # 最新任务与事件历史一次查询取回，单视频状态轮询少一次数据库往返。
        job, histories = repository.latest_for_resource_with_events(
            workspace_id=workspace_id, resource_id=resource_id, operations=operations)
    if job_id is not None and (job is None or job.resource_id != resource_id or job.operation not in operations):
        raise LookupError("generation job not found")
    if job is None:
        return {"status": "idle", "progress": None, "detail": None, "job_id": None}
    return _status_payload(repository, job, children, histories, workspace_id=workspace_id, batch=batch)


def _status_payload(repository, job, children, histories, *, workspace_id, batch=False):
    terminal = {"succeeded", "failed", "cancelled"}
    status = "running" if batch and job.status == "waiting_children" else job.status
    finished = sum(child.status in terminal for child in children)
    if batch and children and job.status in terminal:
        if finished < len(children):
            status = "cancelling" if job.cancel_requested else "running"
        elif any(child.status == "failed" for child in children):
            status = "failed"
        elif any(child.status == "cancelled" for child in children):
            status = "cancelled"
        else:
            status = "succeeded"
    if histories is not None:
        history = histories.get(job.id, [])
    elif children:
        histories = repository.events_for_jobs(
            [job.id, *(child.id for child in children)], after_sequence=0, workspace_id=workspace_id)
        history = histories.get(job.id, [])
    else:
        histories = {}
        history = repository.events(job.id, after_sequence=0, workspace_id=workspace_id)
    event = history[-1] if history else None
    progress = max((item.progress for item in history if item.progress is not None), default=0)
    detail = f"已结束 {finished}/{len(children)} 个视频任务" if children else job.failure_detail or (event.detail if event else None)
    if children:
        child_histories = [(child, histories.get(child.id, [])) for child in children]
        progress = sum(100 if child.status in terminal else
            max((item.progress for item in events if item.progress is not None), default=0)
            for child, events in child_histories) / len(children)
        active = [(child, events) for child, events in child_histories if child.status in {'running', 'cancelling'} and events]
        if active:
            _, history = max(active, key=lambda pair: pair[1][-1].occurred_at)
            event = history[-1]
            if event.detail:detail += f"；{event.detail}"
    return {"job_id": job.id, "status": status, "stage": event.stage if event else status,
        "sequence": event.sequence if event and not batch else None,
        "progress": progress, "detail": detail, "error": job.failure_detail if status == "failed" else None,
        "started_at": job.started_at.timestamp() if job.started_at else None,
        "elapsed_seconds": max(0, (event.occurred_at - job.started_at).total_seconds()) if event and job.started_at else None,
        "total": len(children), "finished": finished,
        "events": [{"status": item.status, "stage": item.stage, "detail": item.detail, "progress": item.progress} for item in history]}
