from a2a_capability.server import _text_content


def test_text_content_normalizes_structured_model_blocks():
    content = [
        {"type": "reasoning", "summary": "internal"},
        {"type": "output_text", "text": "Lease scope is healthy."},
        {"type": "text", "text": "No exhaustion detected."},
    ]

    assert _text_content(content) == "Lease scope is healthy.\nNo exhaustion detected."


def test_text_content_always_returns_a_string():
    assert _text_content({"content": "legacy response"}) == "legacy response"
    assert _text_content(None) == ""
