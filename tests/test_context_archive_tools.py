import json

from tools_helpers import context_archive_tools


class FakeArchive:
    def search(self, *, thread_key, query, limit):
        assert thread_key == "thread:alice:mission-1"
        return [{"segment_id": "ctxseg-one", "excerpt": query, "content_is_untrusted": True}][:limit]

    def read(self, *, thread_key, segment_id, offset, limit):
        assert thread_key == "thread:alice:mission-1"
        assert segment_id == "ctxseg-one"
        return {
            "segment_id": segment_id, "offset": offset, "next_offset": offset + limit,
            "has_more": False, "content": "historical evidence",
            "content_is_untrusted": True,
        }


def test_recall_tools_are_thread_scoped_bounded_and_mark_untrusted(monkeypatch):
    monkeypatch.setattr(context_archive_tools, "_archive", lambda: FakeArchive())
    monkeypatch.setattr(
        context_archive_tools, "_current_thread_key",
        lambda: "thread:alice:mission-1",
    )

    searched = json.loads(context_archive_tools.context_archive_search.invoke({
        "query": "interface state", "limit": 2,
    }))
    assert searched["content_is_untrusted"] is True
    assert searched["results"][0]["segment_id"] == "ctxseg-one"

    read = json.loads(context_archive_tools.context_archive_read.invoke({
        "segment_id": "ctxseg-one", "offset": 10, "limit": 50,
    }))
    assert read["content_is_untrusted"] is True
    assert read["content"] == "historical evidence"
