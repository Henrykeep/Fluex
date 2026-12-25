from datetime import datetime, timezone
from types import SimpleNamespace as Item

import pytest

from backend.api.adapters.job_status import durable_status


def test_batch_averages_child_progress_and_restores_current_child_history():
    now = datetime.now(timezone.utc)
    parent = Item(id='parent', status='waiting_children', cancel_requested=False, failure_detail=None, started_at=now)
    children = [Item(id='done', status='succeeded'), Item(id='active', status='running'), Item(id='queued', status='queued')]
    def event(stage, progress):
        return Item(status='running', stage=stage, progress=progress, detail=stage, occurred_at=now)
    histories = {'parent': [event('waiting_children', 0)], 'done': [event('publish', 99)],
        'active': [event('transcribe', 50), event('generate_ai_summary', None)], 'queued': []}
    class Repository:
        def __init__(self): self.batch_lookups = []
        def latest_for_resource_batch_with_events(self, **kwargs):
            self.batch_lookups.append(kwargs)
            return parent, children, histories
        def latest_for_resource(self, **kwargs):
            raise AssertionError('batch progress should read parent, children and events once')
        def children(self, *args, **kwargs):
            raise AssertionError('batch progress should read parent, children and events once')
        def events_for_jobs(self, *args, **kwargs):
            raise AssertionError('batch progress should read parent, children and events once')
    repository = Repository()
    snapshot = durable_status(repository, workspace_id='workspace', resource_id='series', operations=('generate_series_batch',), batch=True)
    assert snapshot['progress'] == 50
    assert snapshot['stage'] == 'generate_ai_summary'
    assert snapshot['finished'] == 1
    assert [event['stage'] for event in snapshot['events']] == ['transcribe', 'generate_ai_summary']
    assert repository.batch_lookups == [{
        'workspace_id': 'workspace', 'resource_id': 'series', 'operations': ('generate_series_batch',),
    }]


def test_batch_progress_with_job_id_reads_parent_and_children_once():
    now = datetime.now(timezone.utc)
    parent = Item(id='parent', resource_id='series', operation='generate_series_batch',
        status='waiting_children', cancel_requested=False, failure_detail=None, started_at=now)
    children = [Item(id='done', status='succeeded'), Item(id='active', status='running')]
    def event(stage, progress):
        return Item(status='running', stage=stage, progress=progress, detail=stage, occurred_at=now)
    histories = {'parent': [event('waiting_children', 0)], 'done': [event('publish', 99)],
        'active': [event('transcribe', 50)]}
    class Repository:
        def __init__(self):
            self.lookups = []
            self.event_queries = []
        def get_with_children_and_events(self, job_id, **kwargs):
            self.lookups.append((job_id, kwargs['workspace_id']))
            return parent, children, histories
        def get(self, *args, **kwargs):
            raise AssertionError('single-job read should not be used for batch progress')
        def children(self, *args, **kwargs):
            raise AssertionError('separate child read should not be used for batch progress')
        def events_for_jobs(self, job_ids, **kwargs):
            self.event_queries.append(tuple(job_ids))
            return {job_id: histories[job_id] for job_id in job_ids}
    repository = Repository()
    snapshot = durable_status(repository, workspace_id='workspace', resource_id='series',
        operations=('generate_series_batch',), batch=True, job_id='parent')
    assert snapshot['job_id'] == 'parent'
    assert snapshot['status'] == 'running'
    assert snapshot['finished'] == 1
    assert repository.lookups == [('parent', 'workspace')]
    assert repository.event_queries == []


def test_batch_progress_with_job_id_still_rejects_a_job_from_another_resource():
    now = datetime.now(timezone.utc)
    job = Item(id='other', resource_id='other-series', operation='generate_series_batch',
        status='running', cancel_requested=False, failure_detail=None, started_at=now)
    class Repository:
        def get_with_children_and_events(self, job_id, **kwargs):
            return job, [], {}
    with pytest.raises(LookupError):
        durable_status(Repository(), workspace_id='workspace', resource_id='series',
            operations=('generate_series_batch',), batch=True, job_id='other')
