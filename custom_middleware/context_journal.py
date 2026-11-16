"""Content-free context ledger and transactional trace-delivery outbox."""
from __future__ import annotations

import hashlib
import json
import math
import re
import uuid
from datetime import datetime, timedelta, timezone

SCHEMA = '''
CREATE TABLE IF NOT EXISTS context_operations (
 operation_id TEXT PRIMARY KEY, scope_hash TEXT NOT NULL, thread_hash TEXT NOT NULL,
 writer_token TEXT NOT NULL, status TEXT NOT NULL, context_json TEXT NOT NULL,
 started_at TEXT NOT NULL, updated_at TEXT NOT NULL, lease_until TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS context_operations_scope ON context_operations(scope_hash,status,lease_until);
CREATE TABLE IF NOT EXISTS context_journal_sequence (scope_hash TEXT PRIMARY KEY, sequence INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS context_journal (
 event_id TEXT PRIMARY KEY, operation_id TEXT NOT NULL REFERENCES context_operations(operation_id) ON DELETE CASCADE,
 scope_hash TEXT NOT NULL, thread_hash TEXT NOT NULL, sequence INTEGER NOT NULL,
 event_key TEXT NOT NULL, event_type TEXT NOT NULL, timestamp TEXT NOT NULL,
 payload_json TEXT NOT NULL, delivered_at TEXT,
 UNIQUE(operation_id,event_key), UNIQUE(scope_hash,sequence));
CREATE INDEX IF NOT EXISTS context_journal_outbox ON context_journal(delivered_at,thread_hash);
'''
EVENTS = {
 'context_pressure_detected', 'context_spill_started', 'context_archive_segment_committed',
 'context_checkpoint_committed', 'local_compaction_requested', 'local_compaction_completed',
 'provider_compaction_requested', 'provider_compaction_completed', 'context_compaction_failed',
 'context_generation_activated', 'context_archive_recalled', 'provider_lineage_closed',
 'context_handoff_completed', 'context_archive_expired', 'context_recovery_reconciled',
 'context_operation_completed', 'context_provider_configured',
}
COUNTS = {'generation','parent_generation','before_tokens','after_tokens','reclaimed_tokens',
 'model_window_tokens','estimated_input_tokens','usable_input_tokens','output_reserve_tokens',
 'reasoning_reserve_tokens','tool_prompt_reserve_tokens','minimum_safety_margin_tokens',
 'token_count','byte_count','evidence_count','item_count','expired_segments','latency_ms',
 'input_tokens','output_tokens','attempt','count','policy_revision',
 'safety_margin_tokens','protected_prompt_tokens','tool_schema_tokens'}
COUNTS.update({'base_estimated_input_tokens','calibration_tokens','calibration_sample_count'})
LABELS = {'provider','model_registry_key','strategy','zone','api_mode','outcome','reason',
 'error_type','fallback','phase'}
HASHES = {'checkpoint_checksum','segment_hash'}
FLAGS = {'applied','durable','checkpoint_validated'}
IDENTIFIER = re.compile(r'^[A-Za-z0-9_.:@/-]{1,160}$')


def now():
    return datetime.now(timezone.utc).isoformat()


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def safe_payload(value):
    """No arbitrary strings, nested dictionaries, exception bodies or text fields."""
    result = {}
    for key, item in (value or {}).items():
        if key in COUNTS and isinstance(item, (int, float)) and not isinstance(item, bool):
            if math.isfinite(item) and 0 <= item <= 10**12:
                result[key] = item
        elif key in LABELS and isinstance(item, str) and IDENTIFIER.fullmatch(item):
            result[key] = item
        elif key in HASHES and isinstance(item, str) and re.fullmatch(r'[a-f0-9]{64}', item):
            result[key] = item
        elif key in FLAGS and isinstance(item, bool):
            result[key] = item
    return result


def runtime_context(explicit=None):
    raw = {}
    try:
        from langgraph.config import get_config
        raw.update(((get_config() or {}).get('metadata') or {}).get('workerxy_context') or {})
    except Exception:
        pass
    raw.update(explicit or {})
    result = {key:value for key in ('trace_id','session_id','run_id','turn_id','agent')
        if isinstance((value := raw.get(key)), str) and IDENTIFIER.fullmatch(value)}
    owner_hash = raw.get('owner_hash')
    if isinstance(owner_hash, str) and re.fullmatch(r'[a-f0-9]{64}', owner_hash):
        result['owner_hash'] = owner_hash
    if isinstance(raw.get('policy_revision'), int):
        result['policy_revision'] = max(0, raw['policy_revision'])
    return result


class JournalConflict(RuntimeError):
    pass


def begin(connection, scope_key, context=None, *, scope_hash=None, thread_hash=None):
    timestamp = now()
    op = {'operation_id':'ctxop-' + uuid.uuid4().hex, 'writer_token':uuid.uuid4().hex,
        'scope_hash':scope_hash or digest(scope_key), 'thread_hash':thread_hash or digest(scope_key.rsplit(':branch:', 1)[0])}
    connection.execute('INSERT INTO context_operations VALUES(?,?,?,?,?,?,?,?,?)', (
        op['operation_id'], op['scope_hash'], op['thread_hash'], op['writer_token'], 'running',
        json.dumps(runtime_context(context), sort_keys=True), timestamp, timestamp,
        (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()))
    return op


def check(connection, operation):
    row = connection.execute('SELECT * FROM context_operations WHERE operation_id=?',
        (operation['operation_id'],)).fetchone()
    if (row is None or row['writer_token'] != operation['writer_token']
            or row['scope_hash'] != operation['scope_hash']
            or row['status'] not in ('running','portable_committed') or row['lease_until'] < now()):
        raise JournalConflict('Context operation lease is no longer current')
    return row


def append(connection, operation, event_type, payload=None, *, key=None):
    if event_type not in EVENTS:
        raise ValueError('Unsupported context journal event')
    row = check(connection, operation)
    key = key or event_type
    previous = connection.execute('SELECT event_id FROM context_journal WHERE operation_id=? AND event_key=?',
        (operation['operation_id'], key)).fetchone()
    if previous:
        return previous['event_id']
    scope = operation['scope_hash']
    connection.execute('INSERT INTO context_journal_sequence VALUES(?,1) ON CONFLICT(scope_hash) DO UPDATE SET sequence=sequence+1', (scope,))
    sequence = connection.execute('SELECT sequence FROM context_journal_sequence WHERE scope_hash=?', (scope,)).fetchone()[0]
    event_id = 'ctxevt-' + digest(operation['operation_id'] + ':' + key)
    timestamp = now()
    context = json.loads(row['context_json'])
    value = {**context, 'summary':safe_payload(payload)}
    connection.execute('INSERT INTO context_journal VALUES(?,?,?,?,?,?,?,?,?,?)', (
        event_id, operation['operation_id'], scope, row['thread_hash'], sequence, key, event_type,
        timestamp, json.dumps(value, sort_keys=True), None if context.get('trace_id') else timestamp))
    connection.execute('UPDATE context_operations SET updated_at=?,lease_until=? WHERE operation_id=?', (
        timestamp, (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat(), operation['operation_id']))
    return event_id


def finish(connection, operation, *, failed=False, payload=None):
    append(connection, operation, 'context_compaction_failed' if failed else 'context_operation_completed', payload)
    connection.execute('UPDATE context_operations SET status=?,updated_at=? WHERE operation_id=?',
        ('failed' if failed else 'completed', now(), operation['operation_id']))


def reconcile(connection):
    """Fence expired writers only. Never roll back an activated generation."""
    rows = connection.execute("SELECT * FROM context_operations WHERE status IN ('running','portable_committed') AND lease_until<?", (now(),)).fetchall()
    for row in rows:
        op = dict(row)
        # Renew under the write transaction solely to append the recovery result;
        # replace the token so the old process can never resume committing.
        token = uuid.uuid4().hex
        connection.execute('UPDATE context_operations SET writer_token=?,lease_until=? WHERE operation_id=?',
            (token, (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat(), row['operation_id']))
        op['writer_token'] = token
        committed = connection.execute("SELECT 1 FROM context_journal WHERE operation_id=? AND event_type='context_generation_activated'", (row['operation_id'],)).fetchone()
        append(connection, op, 'context_recovery_reconciled', {
            'outcome':'committed' if committed else 'interrupted',
            'reason':'committed_state_preserved' if committed else 'no_state_change_recorded'})
        connection.execute("UPDATE context_operations SET status='recovered',updated_at=? WHERE operation_id=?", (now(), row['operation_id']))
    return len(rows)


def public_event(row):
    value = json.loads(row['payload_json'])
    return {'event_id':row['event_id'], 'context_operation_id':row['operation_id'],
        'branch':row['scope_hash'], 'sequence':row['sequence'],
        'event_type':row['event_type'], 'timestamp':row['timestamp'], **value}


def project(archive, trace_db, *, trace_id=None, limit=500):
    """At-least-once transfer; the trace writer commits idempotently before ACK."""
    with archive._lock, archive._connect() as connection:
        condition = " AND json_extract(payload_json,'$.trace_id')=?" if trace_id else ''
        params = (trace_id, max(1, min(limit, 1000))) if trace_id else (max(1, min(limit, 1000)),)
        rows = connection.execute('SELECT * FROM context_journal WHERE delivered_at IS NULL' + condition + ' ORDER BY timestamp,scope_hash,sequence LIMIT ?', params).fetchall()
    events = [public_event(row) for row in rows]
    if trace_id:
        events = [event for event in events if event.get('trace_id') == trace_id]
    if not events:
        return 0
    accepted = trace_db.ingest_context_events(events)
    with archive._lock, archive._connect() as connection:
        connection.execute('BEGIN IMMEDIATE')
        connection.executemany('UPDATE context_journal SET delivered_at=? WHERE event_id=? AND delivered_at IS NULL',
            [(now(), event_id) for event_id in accepted])
        connection.execute('COMMIT')
    return len(accepted)


def deliver_available(trace_db, *, trace_id=None):
    """Retry persisted outbox work on run completion and authorized trace reads."""
    import os
    import sqlite3
    from pathlib import Path
    from custom_middleware.context_archive import DurableContextArchive
    path = Path(os.getenv('WORKERXY_CONTEXT_ARCHIVE_DB') or '~/.net-deepagent/context_archive/context.db').expanduser()
    if not path.is_file():
        return 'not_configured'
    # Read-only preflight avoids initializing unrelated/legacy archives during
    # ordinary trace reads. Only this trace's pending work can trigger delivery.
    with sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='context_journal'").fetchone():
            return 'no_events'
        clause = " AND json_extract(payload_json,'$.trace_id')=?" if trace_id else ''
        pending = db.execute('SELECT 1 FROM context_journal WHERE delivered_at IS NULL' + clause + ' LIMIT 1',
            (trace_id,) if trace_id else ()).fetchone()
        clause = " AND json_extract(context_json,'$.trace_id')=?" if trace_id else ''
        expired = db.execute("SELECT 1 FROM context_operations WHERE status IN ('running','portable_committed') AND lease_until<?" + clause + ' LIMIT 1',
            (now(), trace_id) if trace_id else (now(),)).fetchone()
        if pending is None and expired is None:
            return 'available'
    secret = DurableContextArchive.available_secret()
    if not secret:
        return 'unavailable'
    archive = DurableContextArchive(secret=secret, path=path)
    archive.reconcile_operations()
    project(archive, trace_db, trace_id=trace_id)
    return 'available'
