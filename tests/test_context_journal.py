"""Crash, fencing, privacy and at-least-once context trace acceptance."""
import asyncio
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest
from langchain_core.messages import HumanMessage

from custom_middleware.context_archive import DurableContextArchive, ContextArchiveConflict
from custom_middleware import context_journal as journal
from services.trace_db import TraceDB

SECRET = 'synthetic-journal-key-over-thirty-two-characters'
KEY = 'thread:alice:session-one:branch:main'
CONTEXT = {'trace_id':'trace-one', 'session_id':'session-one', 'run_id':'run-one',
    'turn_id':'turn-one', 'owner_hash':journal.digest('alice'), 'policy_revision':3}


def archive(tmp_path):
    return DurableContextArchive(secret=SECRET, path=tmp_path / 'archive' / 'context.db')


def start(store, **context):
    return store.start_operation(KEY, context={**CONTEXT, **context},
        budget={'zone':'compact', 'estimated_input_tokens':6000, 'provider':'anthropic'})


def commit(store, operation=None, parent=0):
    return store.commit(conversation_key=KEY, expected_parent=parent,
        source_count=1, source_digest='a' * 64,
        compacted_messages=[HumanMessage(content='portable checkpoint')],
        archived_messages=[HumanMessage(content='RAW_TRANSCRIPT_CANARY password=SECRET_CANARY')],
        token_count=6000, journal_operation=operation)


def rows(store):
    with store._connect() as db:
        return [journal.public_event(row) for row in db.execute('SELECT * FROM context_journal ORDER BY scope_hash,sequence')]


def trace_db(tmp_path, *, owner='alice', session='session-one', trace='trace-one'):
    db = TraceDB(tmp_path / 'traces.db')
    asyncio.run(db.save_trace(trace, session_id=session, owner=owner))
    db.flush()
    return db


def test_intent_and_activation_have_durable_order_and_no_raw_content(tmp_path):
    store = archive(tmp_path)
    operation = start(store)
    assert [e['event_type'] for e in rows(store)] == [
        'context_pressure_detected','context_spill_started','local_compaction_requested']
    commit(store, operation)
    store.finish_operation(operation, payload={'reclaimed_tokens':5000, 'outcome':'completed'})
    events = rows(archive(tmp_path))
    assert [e['event_type'] for e in events] == ['context_pressure_detected','context_spill_started',
        'local_compaction_requested','context_archive_segment_committed','context_checkpoint_committed',
        'local_compaction_completed','context_generation_activated','context_operation_completed']
    assert [e['sequence'] for e in events] == list(range(1, 9))
    assert len({e['context_operation_id'] for e in events}) == 1
    assert all(e['owner_hash'] == journal.digest('alice') and e['run_id'] == 'run-one' for e in events)
    assert 'CANARY' not in json.dumps(events)
    assert 'ctxseg-' not in json.dumps(events)


@pytest.mark.parametrize('event_type', ['context_archive_segment_committed','context_checkpoint_committed','context_generation_activated'])
def test_journal_write_fault_cannot_leave_an_unjournaled_activation(tmp_path, event_type):
    store = archive(tmp_path)
    operation = start(store)
    with store._connect() as db:
        db.execute(f"CREATE TRIGGER fail_event BEFORE INSERT ON context_journal WHEN NEW.event_type='{event_type}' BEGIN SELECT RAISE(ABORT,'injected journal fault'); END")
    with pytest.raises(sqlite3.DatabaseError):
        commit(store, operation)
    assert store.load_active(KEY) is None
    assert store.health()['segments'] == 0
    assert len(rows(store)) == 3  # Intent remains durable; all activation work rolled back.


@pytest.mark.parametrize('committed', [False, True])
def test_crash_reconciliation_fences_old_writer_and_preserves_committed_state(tmp_path, committed):
    store = archive(tmp_path)
    operation = start(store)
    if committed:
        commit(store, operation)
    restarted = archive(tmp_path)
    assert restarted.reconcile_operations() == 0  # Do not steal a live writer's lease.
    with store._connect() as db:
        db.execute("UPDATE context_operations SET lease_until='2000-01-01T00:00:00+00:00'")
    assert restarted.reconcile_operations() == 1
    assert restarted.reconcile_operations() == 0
    recovery = rows(store)[-1]
    assert recovery['event_type'] == 'context_recovery_reconciled'
    assert recovery['summary']['outcome'] == ('committed' if committed else 'interrupted')
    assert (store.load_active(KEY) is not None) == committed
    with pytest.raises(ContextArchiveConflict):
        commit(store, operation, parent=1 if committed else 0)
    with pytest.raises(journal.JournalConflict):
        store.operation_event(operation, 'context_operation_completed')


def test_duplicate_event_and_concurrent_writers_keep_branch_sequence_unique(tmp_path):
    store = archive(tmp_path)
    operation = start(store)
    store.operation_event(operation,'provider_compaction_requested', {'attempt':1})
    store.operation_event(operation,'provider_compaction_requested', {'attempt':99})
    assert sum(e['event_type'] == 'provider_compaction_requested' for e in rows(store)) == 1
    def write(index):
        other = archive(tmp_path)
        op = start(other, run_id=f'run-{index}')
        other.finish_operation(op)
    with ThreadPoolExecutor(max_workers=5) as pool:
        list(pool.map(write, range(8)))
    sequences = [e['sequence'] for e in rows(store)]
    assert sequences == list(range(1,len(sequences)+1))


def test_trace_commit_before_ack_is_retryable_without_duplicates(tmp_path):
    store = archive(tmp_path)
    operation = start(store)
    commit(store, operation)
    store.finish_operation(operation)
    db = trace_db(tmp_path)
    class LostAck:
        def ingest_context_events(self, events):
            db.ingest_context_events(events)
            raise TimeoutError('simulated acknowledgement loss')
    with pytest.raises(TimeoutError):
        journal.project(store, LostAck())
    with store._connect() as connection:
        assert connection.execute('SELECT count(*) FROM context_journal WHERE delivered_at IS NULL').fetchone()[0] == 8
    assert journal.project(archive(tmp_path), db) == 8
    assert journal.project(store, db) == 0
    trace = asyncio.run(db.get_trace('trace-one',owner='alice',is_admin=False))
    assert trace['context_lifecycle']['total'] == 8
    assert len({e['event_id'] for e in trace['context_lifecycle']['events']}) == 8


@pytest.mark.parametrize('owner,session', [('bob','session-one'),('alice','another-session')])
def test_outbox_does_not_project_into_wrong_owner_or_session(tmp_path, owner, session):
    store = archive(tmp_path)
    operation = start(store)
    commit(store, operation)
    store.finish_operation(operation)
    db = trace_db(tmp_path, owner=owner,session=session)
    assert journal.project(store, db) == 0
    trace = asyncio.run(db.get_trace('trace-one'))
    assert trace['context_lifecycle']['events'] == []
    assert asyncio.run(db.get_trace('trace-one',owner='mallory',is_admin=False)) is None


def test_trace_outage_keeps_outbox_and_specific_trace_is_not_starved(tmp_path):
    store = archive(tmp_path)
    wrong = start(store, trace_id='offline-trace')
    store.finish_operation(wrong)
    operation = start(store)
    commit(store, operation)
    store.finish_operation(operation)
    class Offline:
        def ingest_context_events(self, events): raise RuntimeError('offline')
    with pytest.raises(RuntimeError):
        journal.project(store, Offline())
    db = trace_db(tmp_path)
    assert journal.project(store, db, trace_id='trace-one') == 8
    assert len(asyncio.run(db.get_trace('trace-one'))['context_lifecycle']['events']) == 8


def test_safety_filter_and_bounded_trace_pagination(tmp_path):
    store = archive(tmp_path)
    operation = start(store)
    store.operation_event(operation, 'provider_compaction_requested', {
        'prompt':'SECRET_PROMPT_CANARY', 'query':'SECRET_QUERY_CANARY',
        'response_id':'PRIVATE_PROVIDER_ID', 'encrypted_content':'PRIVATE_OPAQUE',
        'error_type':'RuntimeError', 'reason':'password=SECRET_CANARY',
        'before_tokens':float('inf'), 'fallback':{'secret':'PRIVATE_NESTED'}, 'attempt':1})
    store.finish_operation(operation)
    assert 'CANARY' not in json.dumps(rows(store))
    db = trace_db(tmp_path)
    journal.project(store, db)
    first = asyncio.run(db.get_trace('trace-one',context_limit=2))['context_lifecycle']
    assert len(first['events']) == 2 and first['has_more']
    second = asyncio.run(db.get_trace('trace-one',context_limit=2,context_offset=first['next_offset']))['context_lifecycle']
    assert not {e['event_id'] for e in first['events']} & {e['event_id'] for e in second['events']}


@pytest.mark.parametrize('synchronous',[True,False])
@pytest.mark.parametrize('failure',[None,'summarizer','downstream'])
@pytest.mark.asyncio
async def test_runtime_intent_outcome_and_downstream_failures_are_distinct(tmp_path,monkeypatch,synchronous,failure):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock,MagicMock
    from langchain.agents.middleware import ModelRequest
    from langchain_core.messages import RemoveMessage
    from custom_middleware.skill_pruning_middleware import AdvancedContextMiddleware
    checkpoint=('Objective\nInspect\nConstraints\nRead only\nVerified findings\nUnknown\n'
        'Completed actions\nNone\nFailed attempts\nNone\nPending actions\nWait\nEvidence references\nNone')
    class Summarizer:
        def __init__(self,**kwargs): pass
        def before_model(self,state,runtime):
            if failure=='summarizer': raise RuntimeError('SECRET_EXCEPTION_BODY')
            return {'messages':[RemoveMessage(id='__remove_all__'),HumanMessage(content=checkpoint)]}
        async def abefore_model(self,state,runtime): return self.before_model(state,runtime)
    monkeypatch.setenv('WORKERXY_CONTEXT_ARCHIVE_KEY',SECRET)
    monkeypatch.setenv('WORKERXY_CONTEXT_ARCHIVE_DB',str(tmp_path/'archive'/'context.db'))
    monkeypatch.setattr('custom_middleware.skill_pruning_middleware.SummarizationMiddleware',Summarizer)
    monkeypatch.setattr('custom_middleware.context_management.resolve_model_context',
        lambda selected,fallback:('test','anthropic','test',False,8192))
    subject=AdvancedContextMiddleware(max_tokens=8192,strategy='local',summarize_model=object(),
        spill_trigger_ratio=.2,compact_trigger_ratio=.3,critical_ratio=.5,target_ratio=.2,
        output_reserve_tokens=256,reasoning_reserve_tokens=0,tool_prompt_reserve_tokens=0,
        minimum_safety_margin_tokens=1024,minimum_reclaim_tokens=256)
    request=ModelRequest(model=SimpleNamespace(model_name='test'),
        messages=[HumanMessage(content='observation '*1500)],
        state={'session_id':'session-one','workerxy_context_runtime':CONTEXT})
    handler=(MagicMock if synchronous else AsyncMock)(return_value=SimpleNamespace(result=[]),
        side_effect=RuntimeError('SECRET_DOWNSTREAM_BODY') if failure=='downstream' else None)
    async def invoke(req):
        if synchronous: return subject.wrap_model_call(req,handler)
        return await subject.awrap_model_call(req,handler)
    # Normal requests leave only metrics, with no journal/chat operation spam.
    await invoke(request.override(messages=[HumanMessage(content='short')])) if failure!='downstream' else None
    assert rows(subject.context_archive)==[]
    handler.reset_mock()
    if failure:
        with pytest.raises(RuntimeError): await invoke(request)
    else:
        await invoke(request)
    events=rows(subject.context_archive)
    assert events[0]['event_type']=='context_pressure_detected'
    assert events[-1]['event_type']==('context_compaction_failed' if failure=='summarizer' else 'context_operation_completed')
    assert 'SECRET_' not in json.dumps(events)
    if failure=='summarizer':
        handler.assert_not_called()
        assert subject.context_archive.load_active(subject._conversation_key(request)) is None
    else:
        assert '_workerxy_context_operation' not in handler.call_args.args[0].state
        assert handler.call_args.args[0].state['context_operation_id']==events[0]['context_operation_id']
