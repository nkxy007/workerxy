from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import sqlite3

import pytest
from langchain_core.messages import HumanMessage, AIMessage

from custom_middleware.context_archive import (
    ContextArchiveCapacityError,
    ContextArchiveConflict,
    ContextArchiveError,
    ContextArchiveUnavailable,
    DurableContextArchive,
)


SECRET = "test-context-archive-secret-that-is-at-least-thirty-two-bytes"


def archive(tmp_path, *, secret=SECRET, max_scope_bytes=1_048_576):
    return DurableContextArchive(
        secret=secret, path=tmp_path / "context.db",
        retention_hours=24, max_scope_bytes=max_scope_bytes,
    )


def commit(store, key, *, parent=0, source_count=2, suffix="one"):
    source = [HumanMessage(content=f"secret historical evidence {suffix}; password=archive-canary"), HumanMessage(content="continue")]
    compacted = [HumanMessage(content=f"Objective: diagnose edge. Evidence handle: {suffix}")]
    return store.commit(
        conversation_key=key, expected_parent=parent,
        source_count=source_count, source_digest=(str(parent + 1) * 64)[:64],
        compacted_messages=compacted, archived_messages=source, token_count=42,
    )


def test_encrypted_generation_round_trip_contains_no_plaintext(tmp_path):
    store = archive(tmp_path)
    result = commit(store, "thread:alice:session-1:branch:main")
    loaded = store.load_active("thread:alice:session-1:branch:main")
    assert loaded.generation == result.generation == 1
    assert loaded.segment_id == result.segment_id
    assert "Objective: diagnose edge" in loaded.compacted_messages[0].content
    database_bytes = (tmp_path / "context.db").read_bytes()
    assert b"secret historical evidence" not in database_bytes
    assert b"Objective: diagnose edge" not in database_bytes
    recalled = store.read(thread_key="thread:alice:session-1", segment_id=result.segment_id)
    assert "archive-canary" not in recalled["content"]
    assert "<<REDACTED:archive_credential:" in recalled["content"]
    assert (tmp_path / "context.db").stat().st_mode & 0o077 == 0


def test_compare_and_swap_allows_only_one_concurrent_generation(tmp_path):
    store = archive(tmp_path)
    key = "thread:alice:session-cas:branch:main"

    def writer(name):
        try:
            return commit(store, key, suffix=name).generation
        except ContextArchiveConflict:
            return "conflict"

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(writer, ("a", "b")))
    assert sorted(results, key=str) == [1, "conflict"]
    assert store.load_active(key).generation == 1


@pytest.mark.parametrize('table', ['context_scopes', 'context_segments', 'context_checkpoints'])
def test_fault_at_each_generation_write_keeps_old_complete_checkpoint(tmp_path, table):
    store = archive(tmp_path)
    key = 'thread:alice:fault-session:branch:main'
    original = commit(store, key)
    operation = 'UPDATE' if table == 'context_scopes' else 'INSERT'
    condition = 'NEW.active_generation=2' if table == 'context_scopes' else 'NEW.generation=2'
    with sqlite3.connect(tmp_path / 'context.db') as db:
        db.execute(f"CREATE TRIGGER interrupt_generation BEFORE {operation} ON {table} WHEN {condition} BEGIN SELECT RAISE(ABORT,'injected generation failure'); END")
    with pytest.raises(sqlite3.DatabaseError):
        commit(store, key, parent=1, suffix='interrupted')
    restarted = archive(tmp_path)
    recovered = restarted.load_active(key)
    assert recovered.generation == 1 and recovered.segment_id == original.segment_id
    with sqlite3.connect(tmp_path / 'context.db') as db:
        assert db.execute('SELECT count(*) FROM context_checkpoints').fetchone()[0] == 1
        assert db.execute('SELECT count(*) FROM context_segments').fetchone()[0] == 1
        db.execute('DROP TRIGGER interrupt_generation')
    assert commit(restarted, key, parent=1, suffix='recovered').generation == 2


def test_separate_archive_instances_cannot_commit_the_same_parent(tmp_path):
    stores = [archive(tmp_path) for _ in range(8)]
    key = 'thread:alice:multi-writer:branch:main'
    def write(index):
        try: return commit(stores[index], key, suffix=str(index)).generation
        except ContextArchiveConflict: return 'conflict'
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(write, range(8)))
    assert results.count(1) == 1 and results.count('conflict') == 7
    assert archive(tmp_path).load_active(key).generation == 1


def test_opaque_provider_state_roundtrips_but_is_never_returned_as_evidence(tmp_path):
    store = archive(tmp_path)
    key = 'thread:alice:opaque-session:branch:main'
    opaque = {'type':'compaction','id':'cmp-private-provider-id',
        'encrypted_content':'password=opaque-exact-bytes', 'future_field':{'version':17}}
    messages = [HumanMessage(content='Visible verified peer observation.'), AIMessage(content=[opaque])]
    generation = store.commit(conversation_key=key, expected_parent=0, source_count=2,
        source_digest='a'*64, compacted_messages=messages, archived_messages=messages, token_count=42)
    assert store.load_active(key).compacted_messages[1].content == [opaque]
    visible = store.read(thread_key='thread:alice:opaque-session', segment_id=generation.segment_id)['content']
    assert 'Visible verified peer observation.' in visible
    assert 'cmp-private-provider-id' not in visible and 'opaque-exact-bytes' not in visible
    assert store.search(thread_key='thread:alice:opaque-session', query='cmp-private-provider-id') == []


def test_restart_recovery_wrong_key_and_tamper_fail_closed(tmp_path):
    key = "thread:alice:session-restart:branch:main"
    first = archive(tmp_path)
    commit(first, key)
    restarted = archive(tmp_path)
    assert restarted.load_active(key).generation == 1

    wrong_key = archive(tmp_path, secret="different-context-archive-secret-at-least-thirty-two-bytes")
    with pytest.raises(ContextArchiveError, match="authentication"):
        wrong_key.load_active(key)

    with sqlite3.connect(tmp_path / "context.db") as connection:
        connection.execute(
            "UPDATE context_checkpoints SET ciphertext=?", (b"tampered",),
        )
    with pytest.raises(ContextArchiveError, match="authentication"):
        restarted.load_active(key)


def test_search_and_read_are_thread_isolated_and_bounded(tmp_path):
    store = archive(tmp_path)
    alice = commit(store, "thread:alice:session-a:branch:main", suffix="ALICE-CANARY")
    bob = commit(store, "thread:bob:session-b:branch:main", suffix="BOB-CANARY")
    alice_results = store.search(thread_key="thread:alice:session-a", query="ALICE-CANARY")
    assert alice_results[0]["segment_id"] == alice.segment_id
    assert alice_results[0]["content_is_untrusted"] is True
    assert store.search(thread_key="thread:alice:session-a", query="BOB-CANARY") == []
    with pytest.raises(ContextArchiveError, match="unavailable"):
        store.read(thread_key="thread:alice:session-a", segment_id=bob.segment_id)
    page = store.read(thread_key="thread:alice:session-a", segment_id=alice.segment_id, limit=20)
    assert len(page["content"]) <= 20
    assert page["content_is_untrusted"] is True


def test_capacity_cleanup_and_scope_deletion(tmp_path):
    store = archive(tmp_path, max_scope_bytes=1_048_576)
    key = "thread:alice:session-retention:branch:main"
    first = commit(store, key, suffix="old")
    second = commit(store, key, parent=1, suffix="active")
    cleaned = store.cleanup(now=datetime.now(timezone.utc) + timedelta(days=2))
    assert cleaned["expired_segments"] == 1
    assert store.load_active(key).generation == 2
    with pytest.raises(ContextArchiveError, match="unavailable"):
        store.read(thread_key="thread:alice:session-retention", segment_id=first.segment_id)
    assert store.read(thread_key="thread:alice:session-retention", segment_id=second.segment_id)
    assert store.delete_thread("thread:alice:session-retention") == 1
    assert store.load_active(key) is None


def test_invalid_key_and_scope_capacity_fail_closed(tmp_path):
    with pytest.raises(ContextArchiveUnavailable, match="32 bytes"):
        DurableContextArchive(secret="short", path=tmp_path / "short.db")
    store = archive(tmp_path)
    huge = "x" * 1_100_000
    with pytest.raises(ContextArchiveCapacityError):
        store.commit(
            conversation_key="thread:alice:capacity:branch:main", expected_parent=0,
            source_count=1, source_digest="a" * 64,
            compacted_messages=[HumanMessage(content="summary")],
            archived_messages=[HumanMessage(content=huge)], token_count=300_000,
        )


def test_capacity_is_shared_across_subagent_branches_of_one_session(tmp_path):
    store = archive(tmp_path)
    payload = "e" * 600_000
    store.commit(
        conversation_key="thread:alice:one-session:branch:main", expected_parent=0,
        source_count=1, source_digest="a" * 64,
        compacted_messages=[HumanMessage(content="summary")],
        archived_messages=[HumanMessage(content=payload)], token_count=150_000,
    )
    with pytest.raises(ContextArchiveCapacityError):
        store.commit(
            conversation_key="thread:alice:one-session:branch:subagent", expected_parent=0,
            source_count=1, source_digest="b" * 64,
            compacted_messages=[HumanMessage(content="summary")],
            archived_messages=[HumanMessage(content=payload)], token_count=150_000,
        )


def test_unsafe_or_symlinked_archive_directory_fails_closed(tmp_path):
    unsafe = tmp_path / "unsafe"
    unsafe.mkdir(mode=0o755)
    unsafe.chmod(0o755)
    with pytest.raises(ContextArchiveUnavailable, match="group or other"):
        DurableContextArchive(secret=SECRET, path=unsafe / "context.db")

    safe = tmp_path / "safe"
    safe.mkdir(mode=0o700)
    link = tmp_path / "linked"
    link.symlink_to(safe, target_is_directory=True)
    with pytest.raises(ContextArchiveUnavailable, match="symbolic link"):
        DurableContextArchive(secret=SECRET, path=link / "context.db")
