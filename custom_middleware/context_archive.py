"""Encrypted, transactional context checkpoint and evidence archive.

The archive is shared by CLI, TUI, Streamlit, and embedded/NOC runtimes.  It
stores no plaintext message content in SQLite and never falls back to plaintext
when the credential-loader-backed key is unavailable.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import sqlite3
import threading
import uuid
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Sequence

from cryptography.fernet import Fernet, InvalidToken
from langchain_core.messages import AnyMessage, message_to_dict, messages_from_dict
from langchain_core.messages.utils import count_tokens_approximately
from custom_middleware.context_evidence import attach_notebook, evidence_entries, text_parts
from custom_middleware import context_journal as journal
from custom_middleware.context_usage import SCHEMA as USAGE_SCHEMA

logger = logging.getLogger(__name__)


class ContextArchiveError(RuntimeError):
    """Base class for safe archive failures."""


class ContextArchiveUnavailable(ContextArchiveError):
    """The encrypted archive cannot be used safely."""


class ContextArchiveConflict(ContextArchiveError):
    """Another writer advanced the context generation first."""


class ContextArchiveCapacityError(ContextArchiveError):
    """The configured encrypted archive ceiling would be exceeded."""


@dataclass(frozen=True)
class DurableGeneration:
    generation: int
    parent_generation: int
    source_count: int
    source_digest: str
    compacted_messages: tuple[AnyMessage, ...]
    segment_id: str
    checkpoint_checksum: str
    created_at: str
    expires_at: str


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _thread_scope(conversation_key: str) -> str:
    return conversation_key.rsplit(":branch:", 1)[0]


def _redact_value(value: Any) -> Any:
    if isinstance(value, str):
        from custom_middleware.netpii_middlewares import suppress_credentials

        return suppress_credentials(value, placeholder_prefix="archive_credential")[0]
    if isinstance(value, list):
        return [_redact_value(item) for item in value]
    if isinstance(value, tuple):
        return [_redact_value(item) for item in value]
    if isinstance(value, dict):
        if value.get('type') in ('compaction', 'reasoning') and isinstance(value.get('encrypted_content'), str):
            # Provider ciphertext is typed opaque state, not text to redact or
            # interpret. The entire block remains inside the encrypted store.
            return deepcopy(value)
        return {key: _redact_value(item) for key, item in value.items()}
    return value


def _serialize_messages(messages: Sequence[AnyMessage]) -> bytes:
    value = [_redact_value(message_to_dict(item)) for item in messages]
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str).encode("utf-8")


def _deserialize_messages(value: bytes) -> tuple[AnyMessage, ...]:
    try:
        raw = json.loads(value.decode("utf-8"))
        if not isinstance(raw, list) or len(raw) > 10_000:
            raise ValueError("message payload is outside its bounds")
        return tuple(messages_from_dict(raw))
    except Exception as exc:
        raise ContextArchiveError("Encrypted context payload is invalid") from exc


def _evidence_text(messages: Sequence[AnyMessage]) -> str:
    """Human-readable evidence excludes opaque state and non-text blocks."""
    return '\n'.join(part for message in messages for part in text_parts(message))


def redact_context_messages(messages: Sequence[AnyMessage]) -> tuple[AnyMessage, ...]:
    """Apply archive-equivalent redaction to model-visible portable state too."""
    return _deserialize_messages(_serialize_messages(messages))


class DurableContextArchive:
    """SQLite metadata plus Fernet-encrypted immutable context payloads."""

    def __init__(
        self,
        *,
        secret: str,
        path: str | Path | None = None,
        retention_hours: int = 168,
        max_scope_bytes: int = 33_554_432,
    ) -> None:
        if not isinstance(secret, str) or len(secret.encode("utf-8")) < 32:
            raise ContextArchiveUnavailable("WORKERXY_CONTEXT_ARCHIVE_KEY must contain at least 32 bytes")
        if not 1 <= retention_hours <= 8_760:
            raise ContextArchiveUnavailable("Context archive retention is invalid")
        if not 1_048_576 <= max_scope_bytes <= 268_435_456:
            raise ContextArchiveUnavailable("Context archive byte ceiling is invalid")
        key = base64.urlsafe_b64encode(hashlib.sha256(secret.encode("utf-8")).digest())
        self._fernet = Fernet(key)
        self.path = Path(
            path or os.environ.get("WORKERXY_CONTEXT_ARCHIVE_DB")
            or "~/.net-deepagent/context_archive/context.db"
        ).expanduser()
        self.retention_hours = retention_hours
        self.max_scope_bytes = max_scope_bytes
        self._lock = threading.RLock()
        parent_existed = self.path.parent.exists()
        if self.path.is_symlink() or self.path.parent.is_symlink():
            raise ContextArchiveUnavailable("Context archive path must not be a symbolic link")
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if not parent_existed:
            self.path.parent.chmod(0o700)
        elif self.path.parent.stat().st_mode & 0o077:
            raise ContextArchiveUnavailable(
                "Context archive directory must not be accessible by group or other users"
            )
        self._migrate()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA synchronous=FULL")
        return connection

    def _migrate(self) -> None:
        with self._lock, self._connect() as connection:
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS context_scopes (
                    scope_hash TEXT PRIMARY KEY,
                    thread_hash TEXT NOT NULL,
                    active_generation INTEGER NOT NULL DEFAULT 0,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS context_scopes_thread
                    ON context_scopes(thread_hash, updated_at DESC);
                CREATE TABLE IF NOT EXISTS context_segments (
                    segment_id TEXT PRIMARY KEY,
                    scope_hash TEXT NOT NULL,
                    thread_hash TEXT NOT NULL,
                    generation INTEGER NOT NULL,
                    ciphertext BLOB NOT NULL,
                    checksum TEXT NOT NULL,
                    byte_count INTEGER NOT NULL,
                    token_count INTEGER NOT NULL,
                    created_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    tombstoned INTEGER NOT NULL DEFAULT 0,
                    FOREIGN KEY(scope_hash) REFERENCES context_scopes(scope_hash) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS context_segments_scope
                    ON context_segments(scope_hash, generation DESC);
                CREATE INDEX IF NOT EXISTS context_segments_thread
                    ON context_segments(thread_hash, created_at DESC);
                CREATE TABLE IF NOT EXISTS context_checkpoints (
                    scope_hash TEXT NOT NULL,
                    generation INTEGER NOT NULL,
                    parent_generation INTEGER NOT NULL,
                    source_count INTEGER NOT NULL,
                    source_digest TEXT NOT NULL,
                    segment_id TEXT NOT NULL,
                    ciphertext BLOB NOT NULL,
                    checksum TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    PRIMARY KEY(scope_hash, generation),
                    FOREIGN KEY(scope_hash) REFERENCES context_scopes(scope_hash) ON DELETE CASCADE,
                    FOREIGN KEY(segment_id) REFERENCES context_segments(segment_id)
                );
            """)
            connection.executescript(journal.SCHEMA)
            connection.executescript(USAGE_SCHEMA)
        try:
            self.path.chmod(0o600)
        except OSError:
            pass

    @staticmethod
    def available_secret() -> str:
        from utils.credentials_helper import get_credential

        return str(get_credential("WORKERXY_CONTEXT_ARCHIVE_KEY") or "")

    def commit(
        self,
        *,
        conversation_key: str,
        expected_parent: int,
        source_count: int,
        source_digest: str,
        compacted_messages: Sequence[AnyMessage],
        archived_messages: Sequence[AnyMessage],
        token_count: int,
        max_checkpoint_tokens: int | None = None,
        journal_operation: dict | None = None,
    ) -> DurableGeneration:
        if not conversation_key or source_count < 1 or not compacted_messages or not archived_messages:
            raise ContextArchiveError("Context generation is incomplete")
        if len(source_digest) != 64:
            raise ContextArchiveError("Context source digest is invalid")
        scope_hash = _hash(conversation_key)
        thread_hash = _hash(_thread_scope(conversation_key))
        archive_plain = _serialize_messages(archived_messages)
        archive_checksum = hashlib.sha256(archive_plain).hexdigest()
        archive_ciphertext = self._fernet.encrypt(archive_plain)
        now = _utc_now()
        created_at = now.isoformat()
        expires_at = (now + timedelta(hours=self.retention_hours)).isoformat()
        segment_id = f"ctxseg-{uuid.uuid4().hex}"
        entries = evidence_entries(_deserialize_messages(archive_plain), segment_id, created_at)

        with self._lock, self._connect() as connection:
            try:
                connection.execute("BEGIN IMMEDIATE")
                operation = journal_operation or journal.begin(connection, conversation_key)
                try:
                    journal.check(connection, operation)
                except journal.JournalConflict as exc:
                    raise ContextArchiveConflict(str(exc)) from exc
                if operation['scope_hash'] != scope_hash:
                    raise ContextArchiveConflict('Context operation belongs to another branch')
                if journal_operation is None:
                    journal.append(connection, operation, 'context_spill_started', {'before_tokens':token_count})
                    journal.append(connection, operation, 'local_compaction_requested')
                row = connection.execute(
                    "SELECT active_generation FROM context_scopes WHERE scope_hash=?",
                    (scope_hash,),
                ).fetchone()
                active = int(row["active_generation"]) if row else 0
                if active != expected_parent:
                    raise ContextArchiveConflict(
                        f"Context generation advanced from {expected_parent} to {active}"
                    )
                prior = connection.execute(
                    'SELECT ciphertext,checksum FROM context_checkpoints WHERE scope_hash=? AND generation=?',
                    (scope_hash, active),
                ).fetchone()
                previous = _deserialize_messages(self._decrypt_segment(prior)) if prior is not None else ()
                compacted_messages = attach_notebook(
                    compacted_messages, entries, segment_id=segment_id,
                    archived_at=created_at, previous=previous,
                )
                if (max_checkpoint_tokens is not None
                        and count_tokens_approximately(compacted_messages) > max_checkpoint_tokens):
                    raise ContextArchiveCapacityError('Checkpoint and evidence index exceed the compacted budget')
                checkpoint_plain = _serialize_messages(compacted_messages)
                checkpoint_checksum = hashlib.sha256(checkpoint_plain).hexdigest()
                checkpoint_ciphertext = self._fernet.encrypt(checkpoint_plain)
                used = connection.execute(
                    "SELECT COALESCE(SUM(byte_count),0) AS total FROM context_segments "
                    "WHERE thread_hash=? AND tombstoned=0",
                    (thread_hash,),
                ).fetchone()["total"]
                projected_bytes = int(used) + len(archive_plain)
                if projected_bytes > self.max_scope_bytes:
                    raise ContextArchiveCapacityError("Context archive session byte ceiling reached")
                if projected_bytes >= int(self.max_scope_bytes * 0.75):
                    logger.warning(
                        "Context archive session storage is at %.1f%% of its configured ceiling",
                        projected_bytes * 100 / self.max_scope_bytes,
                    )
                generation = active + 1
                connection.execute(
                    "INSERT INTO context_scopes(scope_hash,thread_hash,active_generation,updated_at) "
                    "VALUES(?,?,?,?) ON CONFLICT(scope_hash) DO UPDATE SET "
                    "active_generation=excluded.active_generation,updated_at=excluded.updated_at",
                    (scope_hash, thread_hash, generation, created_at),
                )
                connection.execute(
                    "INSERT INTO context_segments VALUES(?,?,?,?,?,?,?,?,?,?,0)",
                    (segment_id, scope_hash, thread_hash, generation, archive_ciphertext,
                     archive_checksum, len(archive_plain), int(token_count), created_at, expires_at),
                )
                connection.execute(
                    "INSERT INTO context_checkpoints VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (scope_hash, generation, expected_parent, source_count, source_digest,
                     segment_id, checkpoint_ciphertext, checkpoint_checksum, created_at, expires_at),
                )
                journal.append(connection, operation, 'context_archive_segment_committed', {
                    'generation':generation, 'segment_hash':_hash(segment_id),
                    'byte_count':len(archive_plain), 'token_count':token_count, 'evidence_count':len(entries)})
                journal.append(connection, operation, 'context_checkpoint_committed', {
                    'generation':generation, 'parent_generation':expected_parent,
                    'checkpoint_checksum':checkpoint_checksum, 'checkpoint_validated':True})
                journal.append(connection, operation, 'local_compaction_completed', {
                    'generation':generation, 'before_tokens':token_count,
                    'after_tokens':count_tokens_approximately(compacted_messages), 'durable':True})
                journal.append(connection, operation, 'context_generation_activated', {
                    'generation':generation, 'parent_generation':expected_parent})
                connection.execute("UPDATE context_operations SET status='portable_committed' WHERE operation_id=?", (operation['operation_id'],))
                if journal_operation is None:
                    journal.finish(connection, operation)
                connection.execute("COMMIT")
            except Exception:
                connection.execute("ROLLBACK")
                raise
        return DurableGeneration(
            generation=generation, parent_generation=expected_parent,
            source_count=source_count, source_digest=source_digest,
            compacted_messages=tuple(compacted_messages), segment_id=segment_id,
            checkpoint_checksum=checkpoint_checksum, created_at=created_at,
            expires_at=expires_at,
        )

    def start_operation(self, conversation_key: str, *, context=None, budget=None, portable=True):
        with self._lock, self._connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            journal.reconcile(connection)
            operation = journal.begin(connection, conversation_key, context)
            journal.append(connection, operation, 'context_pressure_detected', budget)
            if portable:
                journal.append(connection, operation, 'context_spill_started')
                journal.append(connection, operation, 'local_compaction_requested')
            connection.execute('COMMIT')
        return operation

    def operation_event(self, operation, event_type, payload=None, *, key=None):
        with self._lock, self._connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            journal.append(connection, operation, event_type, payload, key=key)
            connection.execute('COMMIT')

    def finish_operation(self, operation, *, failed=False, payload=None):
        with self._lock, self._connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            journal.finish(connection, operation, failed=failed, payload=payload)
            connection.execute('COMMIT')

    def reconcile_operations(self):
        with self._lock, self._connect() as connection:
            connection.execute('BEGIN IMMEDIATE')
            count = journal.reconcile(connection)
            connection.execute('COMMIT')
        return count

    def record_point(self, conversation_key, event_type, payload=None, *, context=None, connection=None):
        if connection is not None:
            operation = journal.begin(connection, conversation_key, context)
            journal.append(connection, operation, event_type, payload)
            if event_type == 'provider_lineage_closed':
                journal.append(connection, operation, 'context_handoff_completed', {'outcome':'prepared'})
            journal.finish(connection, operation)
            return
        with self._lock, self._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            self.record_point(conversation_key, event_type, payload, context=context, connection=db)
            db.execute('COMMIT')

    def load_active(self, conversation_key: str) -> DurableGeneration | None:
        scope_hash = _hash(conversation_key)
        with self._lock, self._connect() as connection:
            row = connection.execute(
                "SELECT c.* FROM context_checkpoints c JOIN context_scopes s "
                "ON s.scope_hash=c.scope_hash AND s.active_generation=c.generation "
                "WHERE c.scope_hash=?",
                (scope_hash,),
            ).fetchone()
        if row is None:
            return None
        try:
            plain = self._fernet.decrypt(bytes(row["ciphertext"]))
        except InvalidToken as exc:
            raise ContextArchiveError("Context checkpoint authentication failed") from exc
        if hashlib.sha256(plain).hexdigest() != row["checksum"]:
            raise ContextArchiveError("Context checkpoint checksum failed")
        return DurableGeneration(
            generation=int(row["generation"]),
            parent_generation=int(row["parent_generation"]),
            source_count=int(row["source_count"]),
            source_digest=str(row["source_digest"]),
            compacted_messages=_deserialize_messages(plain),
            segment_id=str(row["segment_id"]), checkpoint_checksum=str(row["checksum"]),
            created_at=str(row["created_at"]), expires_at=str(row["expires_at"]),
        )

    def search(self, *, thread_key: str, query: str, limit: int = 5) -> list[dict[str, Any]]:
        results = self._search(thread_key=thread_key, query=query, limit=limit)
        self.record_point(thread_key + ':branch:recall', 'context_archive_recalled',
            {'phase':'search', 'count':len(results)})
        return results

    def _search(self, *, thread_key: str, query: str, limit: int = 5) -> list[dict[str, Any]]:
        normalized = str(query or "").strip().casefold()
        if not normalized or len(normalized) > 500:
            raise ContextArchiveError("Archive search query is invalid")
        limit = max(1, min(int(limit), 10))
        thread_hash = _hash(thread_key)
        results: list[dict[str, Any]] = []
        with self._lock, self._connect() as connection:
            rows = connection.execute(
                "SELECT segment_id,generation,ciphertext,checksum,token_count,created_at "
                "FROM context_segments WHERE thread_hash=? AND tombstoned=0 "
                "ORDER BY created_at DESC",
                (thread_hash,),
            )
            for row in rows:
                messages = _deserialize_messages(self._decrypt_segment(row))
                text = _evidence_text(messages)
                entries = evidence_entries(messages, row['segment_id'], row['created_at'])
                matched = False
                for entry in reversed(entries):
                    output = text[entry['archive_offset']:entry['archive_offset'] + entry['length']]
                    searchable = ' '.join(str(entry.get(key) or '') for key in ('device', 'command', 'tool_name')) + '\n' + output
                    if not all(term in searchable.casefold() for term in normalized.split()):
                        continue
                    matched = True
                    results.append({**entry, 'generation':row['generation'],
                        'excerpt':output[:1_000], 'content_is_untrusted':True})
                    if len(results) >= limit:
                        return results
                position = text.casefold().find(normalized)
                if matched or position < 0:
                    continue
                start = max(0, position - 240)
                results.append({
                    "segment_id": row["segment_id"], "generation": row["generation"],
                    "token_count": row["token_count"], "created_at": row["created_at"],
                    "offset": start, "excerpt": text[start:position + len(normalized) + 480][:1_000],
                    "content_is_untrusted": True,
                })
                if len(results) >= limit:
                    return results
        return results

    def read(self, *, thread_key: str, segment_id: str, offset: int = 0, limit: int = 4_000,
             evidence_id: str = '') -> dict[str, Any]:
        result = self._read(thread_key=thread_key, segment_id=segment_id, offset=offset,
            limit=limit, evidence_id=evidence_id)
        self.record_point(thread_key + ':branch:recall', 'context_archive_recalled',
            {'phase':'read', 'generation':result['generation'], 'byte_count':len(result['content'].encode())})
        return result

    def _read(self, *, thread_key: str, segment_id: str, offset: int = 0, limit: int = 4_000,
             evidence_id: str = '') -> dict[str, Any]:
        if not segment_id.startswith("ctxseg-") or len(segment_id) > 80:
            raise ContextArchiveError("Archive segment ID is invalid")
        offset = max(0, int(offset))
        limit = max(1, min(int(limit), 8_000))
        thread_hash = _hash(thread_key)
        with self._lock, self._connect() as connection:
            row = connection.execute(
                "SELECT segment_id,generation,ciphertext,checksum,token_count,created_at "
                "FROM context_segments WHERE segment_id=? AND thread_hash=? AND tombstoned=0",
                (segment_id, thread_hash),
            ).fetchone()
        if row is None:
            raise ContextArchiveError("Archive segment is unavailable")
        plain = self._decrypt_segment(row)
        messages = _deserialize_messages(plain)
        text = _evidence_text(messages)
        metadata = {}
        if evidence_id:
            entry = next((item for item in evidence_entries(messages, segment_id, row['created_at'])
                if item['evidence_id'] == evidence_id), None)
            if entry is None:
                raise ContextArchiveError('Archive evidence reference is unavailable')
            text = text[entry['archive_offset']:entry['archive_offset'] + entry['length']]
            metadata = {'evidence':entry, 'evidence_id':evidence_id,
                'archive_offset':entry['archive_offset'] + offset}
        return {
            **metadata,
            "segment_id": segment_id, "generation": row["generation"],
            "offset": offset, "next_offset": min(len(text), offset + limit),
            "has_more": offset + limit < len(text), "content": text[offset:offset + limit],
            "content_is_untrusted": True,
        }

    def _decrypt_segment(self, row: sqlite3.Row) -> bytes:
        try:
            plain = self._fernet.decrypt(bytes(row["ciphertext"]))
        except InvalidToken as exc:
            raise ContextArchiveError("Archive segment authentication failed") from exc
        if hashlib.sha256(plain).hexdigest() != row["checksum"]:
            raise ContextArchiveError("Archive segment checksum failed")
        return plain

    def cleanup(self, *, now: datetime | None = None) -> dict[str, int]:
        cutoff = (now or _utc_now()).astimezone(timezone.utc).isoformat()
        with self._lock, self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            rows = connection.execute(
                "SELECT segment_id,scope_hash,thread_hash FROM context_segments seg WHERE expires_at<? "
                "AND NOT EXISTS (SELECT 1 FROM context_scopes s WHERE "
                "s.scope_hash=seg.scope_hash AND s.active_generation=seg.generation)",
                (cutoff,),
            ).fetchall()
            ids = [str(row["segment_id"]) for row in rows]
            if ids:
                connection.executemany("UPDATE context_segments SET tombstoned=1,ciphertext=X'' WHERE segment_id=?", [(item,) for item in ids])
                for scope in {row['scope_hash'] for row in rows}:
                    previous = connection.execute('SELECT context_json FROM context_operations WHERE scope_hash=? ORDER BY started_at DESC LIMIT 1', (scope,)).fetchone()
                    # An opaque maintenance scope groups expiration without exposing paths or content.
                    thread = next(row['thread_hash'] for row in rows if row['scope_hash'] == scope)
                    operation = journal.begin(connection, '', json.loads(previous[0]) if previous else {},
                        scope_hash=scope, thread_hash=thread)
                    journal.append(connection, operation, 'context_archive_expired', {
                        'expired_segments':sum(row['scope_hash'] == scope for row in rows)})
                    journal.finish(connection, operation)
            journal.reconcile(connection)
            # Content-free history has a 30-day retention. Undelivered events are
            # kept for retry; source deletion explicitly clears its own journal.
            connection.execute('DELETE FROM context_journal WHERE delivered_at IS NOT NULL AND timestamp<?',
                ((datetime.now(timezone.utc) - timedelta(days=30)).isoformat(),))
            connection.execute("DELETE FROM context_operations WHERE status NOT IN ('running','portable_committed') AND NOT EXISTS (SELECT 1 FROM context_journal j WHERE j.operation_id=context_operations.operation_id)")
            connection.execute('DELETE FROM context_usage_samples WHERE recorded_at<?',
                ((datetime.now(timezone.utc) - timedelta(days=30)).isoformat(),))
            connection.execute("COMMIT")
        return {"expired_segments": len(ids)}

    def delete_scope(self, conversation_key: str) -> None:
        with self._lock, self._connect() as connection:
            connection.execute("DELETE FROM context_scopes WHERE scope_hash=?", (_hash(conversation_key),))
            connection.execute('DELETE FROM context_operations WHERE scope_hash=?', (_hash(conversation_key),))
            connection.execute('DELETE FROM context_usage_samples WHERE scope_hash=?', (_hash(conversation_key),))

    def delete_thread(self, thread_key: str) -> int:
        """Delete every main/subagent branch owned by one conversation thread."""
        thread_hash = _hash(thread_key)
        with self._lock, self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            count = int(connection.execute(
                "SELECT COUNT(*) AS total FROM context_scopes WHERE thread_hash=?",
                (thread_hash,),
            ).fetchone()["total"])
            connection.execute("DELETE FROM context_scopes WHERE thread_hash=?", (thread_hash,))
            connection.execute('DELETE FROM context_operations WHERE thread_hash=?', (thread_hash,))
            connection.execute('DELETE FROM context_usage_samples WHERE thread_hash=?', (thread_hash,))
            connection.execute("COMMIT")
        return count

    def health(self) -> dict[str, Any]:
        with self._lock, self._connect() as connection:
            values = connection.execute(
                "SELECT (SELECT COUNT(*) FROM context_scopes) AS scopes, "
                "(SELECT COUNT(*) FROM context_checkpoints) AS checkpoints, "
                "(SELECT COUNT(*) FROM context_segments WHERE tombstoned=0) AS segments, "
                "(SELECT COALESCE(SUM(byte_count),0) FROM context_segments WHERE tombstoned=0) AS bytes"
            ).fetchone()
            pending = connection.execute('SELECT count(*) FROM context_journal WHERE delivered_at IS NULL').fetchone()[0]
            incomplete = connection.execute("SELECT count(*) FROM context_operations WHERE status IN ('running','portable_committed')").fetchone()[0]
            journal_count = connection.execute('SELECT count(*) FROM context_journal').fetchone()[0]
            usage_count = connection.execute('SELECT count(*) FROM context_usage_samples').fetchone()[0]
            usage_matched = connection.execute("SELECT count(*) FROM context_usage_samples WHERE status='matched'").fetchone()[0]
        return {
            "available": True, "encrypted": True,
            "scopes": int(values["scopes"]), "checkpoints": int(values["checkpoints"]),
            "segments": int(values["segments"]), "bytes": int(values["bytes"]),
            'pending_trace_events':int(pending), 'incomplete_context_operations':int(incomplete),
            'journal_events':int(journal_count),
            'usage_feedback_samples':int(usage_count), 'usage_comparable_samples':int(usage_matched),
        }
