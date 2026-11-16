from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import PrivateAttr
from langchain.agents import create_agent
from langchain.agents.middleware import ModelRequest
from langchain_core.messages import HumanMessage, SystemMessage, ToolMessage, RemoveMessage
from langchain_core.messages import AIMessage
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.tools import tool

from custom_middleware.context_management import (
    ContextCheckpoint,
    ContextContractError,
    ContextEvidenceHandle,
    ContextPolicy,
    calculate_context_budget,
)
from custom_middleware.skill_pruning_middleware import AdvancedContextMiddleware
from custom_middleware.skill_pruning_middleware import _internal_summarizer
from custom_middleware.skill_pruning_middleware import (
    PORTABLE_CHECKPOINT_HEADINGS, PortableCheckpointValidationError,
    _validate_portable_checkpoint,
)


def portable_checkpoint(label: str = "edge-1") -> str:
    return f"""Objective
Diagnose {label}
Constraints
Read-only investigation
Verified findings
Peer is down
Completed actions
Captured current evidence
Failed attempts
None
Pending actions
Verify interface Gi0/1
Evidence references
Archived source generation"""


@pytest.mark.parametrize('format_heading', [
    lambda heading: heading,
    lambda heading: f'### {heading}',
    lambda heading: f'**{heading}**',
    lambda heading: f'**{heading}:**',
    lambda heading: f'__{heading}__:',
])
def test_portable_checkpoint_accepts_equivalent_markdown_heading_styles(format_heading):
    text = portable_checkpoint()
    for heading in PORTABLE_CHECKPOINT_HEADINGS:
        text = text.replace(heading, format_heading(heading))
    assert _validate_portable_checkpoint([HumanMessage(content=text)])['checkpoint_sections'] == 7


@pytest.mark.parametrize('headings', [
    PORTABLE_CHECKPOINT_HEADINGS[1:],
    tuple(reversed(PORTABLE_CHECKPOINT_HEADINGS)),
    ('Objective invented', *PORTABLE_CHECKPOINT_HEADINGS[1:]),
])
def test_bold_checkpoint_still_requires_all_exact_sections_in_order(headings):
    text = '\n'.join(f'**{heading}**\nSynthetic section' for heading in headings)
    with pytest.raises(PortableCheckpointValidationError):
        _validate_portable_checkpoint([HumanMessage(content=text)])


def model(name="custom-small", *, responses=False):
    return SimpleNamespace(model_name=name, use_responses_api=responses)


class CopyableResponsesModel(SimpleNamespace):
    """Small Responses-compatible adapter used to verify request wiring."""

    def model_copy(self, *, update):
        return CopyableResponsesModel(**{**vars(self), **update})

    def _get_request_payload(self, messages, **kwargs):
        return {
            "input": [{"role": "user", "content": "portable checkpoint"}],
            "instructions": "protected instructions",
        }


def responses_model(name="gpt-test", *, compact=None):
    sync_compact = compact or AsyncMock()
    return CopyableResponsesModel(
        model_name=name,
        use_responses_api=True,
        root_client=SimpleNamespace(responses=SimpleNamespace(compact=sync_compact)),
        root_async_client=SimpleNamespace(responses=SimpleNamespace(compact=sync_compact)),
    )


def policy(**values):
    defaults = {
        "output_reserve_tokens": 256,
        "reasoning_reserve_tokens": 0,
        "tool_prompt_reserve_tokens": 0,
        "minimum_safety_margin_tokens": 1024,
        "minimum_reclaim_tokens": 256,
    }
    return ContextPolicy(**{**defaults, **values})


def test_context_policy_rejects_unordered_thresholds():
    with pytest.raises(ContextContractError, match="ordered"):
        policy(spill_trigger_ratio=.8, compact_trigger_ratio=.7)


def test_compaction_summarizer_model_is_explicitly_internal():
    model = FakeMessagesListChatModel(responses=[AIMessage(content=portable_checkpoint())])
    summarizer = _internal_summarizer(
        model=model, trigger=("tokens", 1), keep=("messages", 1),
    )

    assert "workerxy:internal" in summarizer.model.config["tags"]
    assert "workerxy:context-compaction" in summarizer.model.config["tags"]
    assert summarizer.model.config["metadata"]["workerxy_internal_kind"] == "context_compaction"


def test_budget_uses_selected_model_and_explicit_reserves(monkeypatch):
    monkeypatch.setattr(
        "custom_middleware.context_management.resolve_model_context",
        lambda selected, fallback: ("selected", "anthropic", "claude-selected", False, 10_000),
    )
    result = calculate_context_budget(
        model=model(),
        messages=[HumanMessage(content="x" * 30_000)],
        system_message=SystemMessage(content="protected"),
        tools=[],
        policy=policy(),
        legacy_max_tokens=128_000,
    )
    assert result.model_window_tokens == 10_000
    assert result.provider == "anthropic"
    assert result.usable_input_tokens < result.model_window_tokens
    assert result.zone in {"spill", "compact", "critical"}


def test_64k_budget_counts_fixed_input_once(monkeypatch):
    monkeypatch.setattr(
        "custom_middleware.context_management.resolve_model_context",
        lambda selected, fallback: ("cerebras_qwen-3.8-27b", "cerebras", "qwen-3.8-27b", False, 64_000),
    )
    result = calculate_context_budget(
        model=model(), messages=[HumanMessage(content="history")],
        system_message=SystemMessage(content="s" * 4_000),
        tools=[{"name": "lookup", "description": "t" * 20_000}],
        policy=ContextPolicy(), legacy_max_tokens=128_000,
    )
    assert result.model_window_tokens == 64_000
    assert result.usable_input_tokens == 43_520
    assert result.estimated_input_tokens == (
        result.message_tokens + result.protected_prompt_tokens + result.tool_schema_tokens
    )
    assert result.tool_schema_tokens > result.tool_prompt_reserve_tokens


def test_checkpoint_checksum_detects_tampering():
    handle = ContextEvidenceHandle("segment-1", "a" * 64, "messages")
    checkpoint = ContextCheckpoint(
        owner_id="alice", session_id="session-1", branch_id="main",
        generation=1, objective="Diagnose edge-1", evidence_handles=(handle,),
    )
    assert len(checkpoint.checksum) == 64
    with pytest.raises(ContextContractError, match="checksum"):
        ContextCheckpoint(
            owner_id="alice", session_id="session-1", branch_id="main",
            generation=1, objective="Changed", checksum=checkpoint.checksum,
        )


@pytest.mark.asyncio
async def test_legacy_middleware_does_not_add_provider_settings():
    middleware = AdvancedContextMiddleware(max_tokens=128_000, summarize_model=None)
    handler = AsyncMock(return_value=SimpleNamespace(result=[]))
    request = ModelRequest(messages=[HumanMessage(content="hello")], model=model(responses=True))
    await middleware.awrap_model_call(request, handler)
    delegated = handler.await_args.args[0]
    assert "context_management" not in (delegated.model_settings or {})
    assert middleware.last_budget is None


@pytest.mark.asyncio
async def test_openai_responses_compaction_is_attached_only_in_pressure_zone(monkeypatch):
    class PortableSummarizer:
        def __init__(self, **kwargs):
            pass

        async def abefore_model(self, state, runtime):
            return {"messages": [
                RemoveMessage(id="__remove_all__"),
                HumanMessage(content=portable_checkpoint("openai automatic")),
                state["messages"][-1],
            ]}

    monkeypatch.setattr(
        "custom_middleware.skill_pruning_middleware.SummarizationMiddleware",
        PortableSummarizer,
    )
    middleware = AdvancedContextMiddleware(
        max_tokens=8_192,
        strategy="hybrid",
        spill_trigger_ratio=.2,
        compact_trigger_ratio=.3,
        critical_ratio=.5,
        target_ratio=.2,
        output_reserve_tokens=256,
        reasoning_reserve_tokens=0,
        tool_prompt_reserve_tokens=0,
        minimum_safety_margin_tokens=1024,
        minimum_reclaim_tokens=256,
        archive_enabled=False,
        summarize_model=object(),
    )
    monkeypatch.setattr(
        "custom_middleware.context_management.resolve_model_context",
        lambda selected, fallback: ("gpt-test", "openai", "gpt-test", True, 8_192),
    )
    handler = AsyncMock(return_value=SimpleNamespace(result=[]))
    request = ModelRequest(
        messages=[
            HumanMessage(content="old evidence " * 1_000),
            HumanMessage(content="continue"),
        ],
        model=responses_model("gpt-test"),
    )
    await middleware.awrap_model_call(request, handler)
    delegated = handler.await_args.args[0]
    assert delegated.model_settings["store"] is False
    assert delegated.model_settings["context_management"] == [{
        "type": "compaction",
        "compact_threshold": middleware.last_budget.compact_threshold_tokens,
    }]
    assert delegated.state["workerxy_context_compaction"]["applied"] is True
    assert delegated.state["workerxy_context_compaction"]["strategy"] == "portable_summary"
    assert delegated.state["workerxy_provider_context"]["status"] == "automatic_compaction_configured"
    assert delegated.model.output_version == "responses/v1"
    assert delegated.state["workerxy_context_budget"]["model_registry_key"] == "gpt-test"


@pytest.mark.asyncio
async def test_openai_native_compaction_requires_valid_portable_checkpoint(monkeypatch):
    monkeypatch.setattr(
        "custom_middleware.context_management.resolve_model_context",
        lambda selected, fallback: ("gpt-test", "openai", "gpt-test", True, 8_192),
    )
    middleware = AdvancedContextMiddleware(
        max_tokens=8_192, strategy="hybrid", spill_trigger_ratio=.2,
        compact_trigger_ratio=.3, critical_ratio=.5, target_ratio=.2,
        output_reserve_tokens=256, reasoning_reserve_tokens=0,
        tool_prompt_reserve_tokens=0, minimum_safety_margin_tokens=1024,
        minimum_reclaim_tokens=256, summarize_model=None, archive_enabled=False,
    )
    handler = AsyncMock(return_value=SimpleNamespace(result=[]))
    await middleware.awrap_model_call(ModelRequest(
        messages=[HumanMessage(content="x" * 12_000)],
        model=responses_model(),
    ), handler)
    delegated = handler.await_args.args[0]
    assert delegated.state["workerxy_context_compaction"]["applied"] is False
    assert "context_management" not in (delegated.model_settings or {})
    assert "workerxy_provider_context" not in delegated.state


@pytest.mark.asyncio
async def test_non_openai_provider_never_receives_openai_compaction(monkeypatch):
    middleware = AdvancedContextMiddleware(
        max_tokens=8_192, strategy="hybrid", spill_trigger_ratio=.2,
        compact_trigger_ratio=.3, critical_ratio=.5, target_ratio=.2,
        output_reserve_tokens=256, reasoning_reserve_tokens=0,
        tool_prompt_reserve_tokens=0, minimum_safety_margin_tokens=1024,
        minimum_reclaim_tokens=256, summarize_model=None,
        archive_enabled=False,
    )
    monkeypatch.setattr(
        "custom_middleware.context_management.resolve_model_context",
        lambda selected, fallback: ("gemini-test", "google_genai", "gemini-test", False, 8_192),
    )
    handler = AsyncMock(return_value=SimpleNamespace(result=[]))
    request = ModelRequest(messages=[HumanMessage(content="x" * 12_000)], model=model("gemini-test"))
    await middleware.awrap_model_call(request, handler)
    delegated = handler.await_args.args[0]
    assert "context_management" not in (delegated.model_settings or {})
    assert middleware.last_budget.provider == "google_genai"


@pytest.mark.asyncio
async def test_standalone_compaction_preserves_opaque_item_and_is_reused(monkeypatch):
    calls = []

    class PortableSummarizer:
        def __init__(self, **kwargs):
            pass

        async def abefore_model(self, state, runtime):
            calls.append("portable")
            return {"messages": [
                RemoveMessage(id="__remove_all__"),
                HumanMessage(content=portable_checkpoint("standalone")),
                state["messages"][-1],
            ]}

    opaque = {
        "type": "compaction", "id": "cmp_123",
        "encrypted_content": "opaque-server-state", "future_field": {"v": 1},
    }
    compact = AsyncMock(return_value=SimpleNamespace(output=[
        {"type": "message", "role": "user", "content": [
            {"type": "input_text", "text": "portable checkpoint"},
        ]},
        opaque,
    ]))
    monkeypatch.setattr(
        "custom_middleware.skill_pruning_middleware.SummarizationMiddleware",
        PortableSummarizer,
    )
    monkeypatch.setattr(
        "custom_middleware.context_management.resolve_model_context",
        lambda selected, fallback: ("gpt-test", "openai", "gpt-test", True, 8_192),
    )
    middleware = AdvancedContextMiddleware(
        max_tokens=8_192, strategy="provider_native_preferred", spill_trigger_ratio=.2,
        compact_trigger_ratio=.3, critical_ratio=.4, target_ratio=.2,
        output_reserve_tokens=256, reasoning_reserve_tokens=0,
        tool_prompt_reserve_tokens=0, minimum_safety_margin_tokens=1024,
        minimum_reclaim_tokens=256, summarize_model=object(), archive_enabled=False,
    )
    history = [
        HumanMessage(content="old evidence " * 1_500),
        HumanMessage(content="continue"),
    ]
    first_handler = AsyncMock(return_value=SimpleNamespace(result=[]))
    await middleware.awrap_model_call(
        ModelRequest(messages=history, model=responses_model(compact=compact)),
        first_handler,
    )
    first = first_handler.await_args.args[0]
    assert compact.await_count == 1
    assert calls == ["portable"]
    assert first.state["workerxy_context_compaction"]["applied"] is True
    assert first.state["workerxy_provider_context"]["status"] == "standalone_compaction_applied"
    assert first.messages[-1].content == [opaque]
    assert first.model_settings["store"] is False

    second_handler = AsyncMock(return_value=SimpleNamespace(result=[]))
    await middleware.awrap_model_call(
        ModelRequest(messages=history, model=responses_model(compact=compact)),
        second_handler,
    )
    second = second_handler.await_args.args[0]
    assert compact.await_count == 1
    assert calls == ["portable"]
    assert second.state["workerxy_provider_context"]["status"] == "standalone_generation_reused"
    assert second.messages[-1].content == [opaque]
    assert second.model.output_version == "responses/v1"


@pytest.mark.asyncio
async def test_standalone_failure_falls_back_to_portable_checkpoint(monkeypatch):
    class PortableSummarizer:
        def __init__(self, **kwargs):
            pass

        async def abefore_model(self, state, runtime):
            return {"messages": [
                RemoveMessage(id="__remove_all__"),
                HumanMessage(content=portable_checkpoint("native failure")),
                state["messages"][-1],
            ]}

    compact = AsyncMock(side_effect=TimeoutError("provider unavailable"))
    monkeypatch.setattr(
        "custom_middleware.skill_pruning_middleware.SummarizationMiddleware",
        PortableSummarizer,
    )
    monkeypatch.setattr(
        "custom_middleware.context_management.resolve_model_context",
        lambda selected, fallback: ("gpt-test", "openai", "gpt-test", True, 8_192),
    )
    middleware = AdvancedContextMiddleware(
        max_tokens=8_192, strategy="provider_native_preferred", spill_trigger_ratio=.2,
        compact_trigger_ratio=.3, critical_ratio=.4, target_ratio=.2,
        output_reserve_tokens=256, reasoning_reserve_tokens=0,
        tool_prompt_reserve_tokens=0, minimum_safety_margin_tokens=1024,
        minimum_reclaim_tokens=256, summarize_model=object(), archive_enabled=False,
    )
    handler = AsyncMock(return_value=SimpleNamespace(result=[]))
    await middleware.awrap_model_call(ModelRequest(
        messages=[HumanMessage(content="old evidence " * 1_500), HumanMessage(content="continue")],
        model=responses_model(compact=compact),
    ), handler)
    delegated = handler.await_args.args[0]
    assert "Objective" in delegated.messages[0].content
    assert delegated.state["workerxy_context_compaction"]["applied"] is True
    assert delegated.state["workerxy_provider_context"] == {
        "status": "standalone_compaction_failed",
        "provider": "openai",
        "api_model_name": "gpt-test",
        "error_type": "TimeoutError",
        "fallback": "portable_checkpoint",
    }


def test_sync_standalone_adapter_preserves_cli_tui_path(monkeypatch):
    class PortableSummarizer:
        def __init__(self, **kwargs):
            pass

        def before_model(self, state, runtime):
            return {"messages": [
                RemoveMessage(id="__remove_all__"),
                HumanMessage(content=portable_checkpoint("sync client")),
                state["messages"][-1],
            ]}

    compact = MagicMock(return_value=SimpleNamespace(output=[{
        "type": "compaction", "id": "cmp_sync", "encrypted_content": "opaque-sync",
    }]))
    monkeypatch.setattr(
        "custom_middleware.skill_pruning_middleware.SummarizationMiddleware",
        PortableSummarizer,
    )
    monkeypatch.setattr(
        "custom_middleware.context_management.resolve_model_context",
        lambda selected, fallback: ("gpt-test", "openai", "gpt-test", True, 8_192),
    )
    selected = responses_model()
    selected.root_client.responses.compact = compact
    middleware = AdvancedContextMiddleware(
        max_tokens=8_192, strategy="provider_native_preferred", spill_trigger_ratio=.2,
        compact_trigger_ratio=.3, critical_ratio=.4, target_ratio=.2,
        output_reserve_tokens=256, reasoning_reserve_tokens=0,
        tool_prompt_reserve_tokens=0, minimum_safety_margin_tokens=1024,
        minimum_reclaim_tokens=256, summarize_model=object(), archive_enabled=False,
    )
    delegated = []
    middleware.wrap_model_call(ModelRequest(
        messages=[HumanMessage(content="old evidence " * 1_500), HumanMessage(content="continue")],
        model=selected,
    ), lambda request: delegated.append(request) or SimpleNamespace(result=[]))
    assert compact.call_count == 1
    assert delegated[0].state["workerxy_provider_context"]["status"] == "standalone_compaction_applied"
    assert delegated[0].messages[-1].content[0]["id"] == "cmp_sync"


@pytest.mark.asyncio
async def test_threaded_mode_reuses_only_exact_response_lineage(monkeypatch):
    class PortableSummarizer:
        def __init__(self, **kwargs):
            pass

        async def abefore_model(self, state, runtime):
            return {"messages": [
                RemoveMessage(id="__remove_all__"),
                HumanMessage(content=portable_checkpoint("threaded")),
                state["messages"][-1],
            ]}

    monkeypatch.setattr(
        "custom_middleware.skill_pruning_middleware.SummarizationMiddleware",
        PortableSummarizer,
    )
    monkeypatch.setattr(
        "custom_middleware.context_management.resolve_model_context",
        lambda selected, fallback: ("gpt-test", "openai", "gpt-test", True, 8_192),
    )
    middleware = AdvancedContextMiddleware(
        max_tokens=8_192, strategy="hybrid", openai_state_mode="previous_response_id",
        spill_trigger_ratio=.2, compact_trigger_ratio=.3, critical_ratio=.5,
        target_ratio=.2, output_reserve_tokens=256, reasoning_reserve_tokens=0,
        tool_prompt_reserve_tokens=0, minimum_safety_margin_tokens=1024,
        minimum_reclaim_tokens=256, summarize_model=object(), archive_enabled=False,
    )
    matching = AIMessage(content="continue", response_metadata={
        "id": "resp_123", "model_provider": "openai", "model_name": "gpt-test",
    })
    handler = AsyncMock(return_value=SimpleNamespace(result=[]))
    await middleware.awrap_model_call(ModelRequest(
        messages=[HumanMessage(content="old evidence " * 1_200), matching],
        model=responses_model(),
    ), handler)
    delegated = handler.await_args.args[0]
    assert delegated.model.use_previous_response_id is True
    assert delegated.model_settings["store"] is True
    assert delegated.state["workerxy_provider_context"]["status"] == "threaded_continuation"

    mismatch = AIMessage(content="continue", response_metadata={
        "id": "resp_other", "model_provider": "openai", "model_name": "gpt-other",
    })
    second = AdvancedContextMiddleware(
        max_tokens=8_192, strategy="hybrid", openai_state_mode="previous_response_id",
        spill_trigger_ratio=.2, compact_trigger_ratio=.3, critical_ratio=.5,
        target_ratio=.2, output_reserve_tokens=256, reasoning_reserve_tokens=0,
        tool_prompt_reserve_tokens=0, minimum_safety_margin_tokens=1024,
        minimum_reclaim_tokens=256, summarize_model=object(), archive_enabled=False,
    )
    second_handler = AsyncMock(return_value=SimpleNamespace(result=[]))
    await second.awrap_model_call(ModelRequest(
        messages=[HumanMessage(content="old evidence " * 1_200), mismatch],
        model=responses_model(),
    ), second_handler)
    delegated = second_handler.await_args.args[0]
    assert delegated.model.use_previous_response_id is False
    assert delegated.state["workerxy_provider_context"]["status"] == "threaded_new_chain"


@pytest.mark.asyncio
@pytest.mark.parametrize("provider,model_name", [
    ("cerebras", "qwen-test"),
    ("openai", "gpt-other"),
])
async def test_opaque_provider_state_is_dropped_on_provider_or_model_switch(
    monkeypatch, provider, model_name,
):
    monkeypatch.setattr(
        "custom_middleware.context_management.resolve_model_context",
        lambda selected, fallback: (
            model_name, provider, model_name, provider == "openai", 64_000,
        ),
    )
    middleware = AdvancedContextMiddleware(
        max_tokens=64_000, strategy="hybrid", summarize_model=None, archive_enabled=False,
    )
    opaque = {"type": "compaction", "id": "cmp_secret", "encrypted_content": "opaque"}
    history = [AIMessage(
        content=[opaque, {"type": "text", "text": "visible checkpoint"}],
        response_metadata={"model_provider": "openai", "model_name": "gpt-test"},
    )]
    handler = AsyncMock(return_value=SimpleNamespace(result=[]))
    await middleware.awrap_model_call(ModelRequest(
        messages=history,
        model=responses_model(model_name) if provider == "openai" else model(model_name),
    ), handler)
    delegated = handler.await_args.args[0]
    assert delegated.messages[0].content == [{"type": "text", "text": "visible checkpoint"}]
    assert delegated.state["workerxy_provider_context"]["status"] == "incompatible_state_dropped"


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["cerebras", "google_genai", "anthropic"])
async def test_provider_neutral_compaction_shrinks_request_and_preserves_recent_context(
    monkeypatch, provider,
):
    class PortableSummarizer:
        def __init__(self, **kwargs):
            pass

        async def abefore_model(self, state, runtime):
            return {
                "messages": [
                    RemoveMessage(id="__remove_all__"),
                    HumanMessage(content=portable_checkpoint()),
                    state["messages"][-1],
                ]
            }

    monkeypatch.setattr(
        "custom_middleware.skill_pruning_middleware.SummarizationMiddleware",
        PortableSummarizer,
    )
    monkeypatch.setattr(
        "custom_middleware.context_management.resolve_model_context",
        lambda selected, fallback: (f"{provider}-test", provider, f"{provider}-test", False, 8_192),
    )
    middleware = AdvancedContextMiddleware(
        max_tokens=8_192, strategy="hybrid", spill_trigger_ratio=.2,
        compact_trigger_ratio=.3, critical_ratio=.5, target_ratio=.2,
        output_reserve_tokens=256, reasoning_reserve_tokens=0,
        tool_prompt_reserve_tokens=0, minimum_safety_margin_tokens=1024,
        minimum_reclaim_tokens=256, summarize_model=object(),
        archive_enabled=False,
    )
    handler = AsyncMock(return_value=SimpleNamespace(result=[]))
    recent = HumanMessage(content="NEXT: verify interface Gi0/1")
    original = [HumanMessage(content=("old evidence " * 700)), recent]
    request = ModelRequest(messages=original, model=model(f"{provider}-test"))
    await middleware.awrap_model_call(request, handler)
    delegated = handler.await_args.args[0]
    assert len(str(delegated.messages)) < len(str(original))
    assert delegated.messages[-1].content == recent.content
    assert "Objective" in delegated.messages[0].content
    assert delegated.state["workerxy_context_compaction"]["applied"] is True
    assert delegated.state["workerxy_context_compaction"]["provider"] == provider
    assert "context_management" not in (delegated.model_settings or {})


@pytest.mark.asyncio
async def test_invalid_portable_checkpoint_never_replaces_source_context(monkeypatch):
    class InvalidSummarizer:
        def __init__(self, **kwargs):
            pass

        async def abefore_model(self, state, runtime):
            return {"messages": [
                RemoveMessage(id="__remove_all__"),
                HumanMessage(content="A vague summary without the required contract"),
            ]}

    monkeypatch.setattr(
        "custom_middleware.skill_pruning_middleware.SummarizationMiddleware",
        InvalidSummarizer,
    )
    monkeypatch.setattr(
        "custom_middleware.context_management.resolve_model_context",
        lambda selected, fallback: ("cerebras-test", "cerebras", "cerebras-test", False, 8_192),
    )
    middleware = AdvancedContextMiddleware(
        max_tokens=8_192, strategy="hybrid", spill_trigger_ratio=.2,
        compact_trigger_ratio=.3, critical_ratio=.5, target_ratio=.2,
        output_reserve_tokens=256, reasoning_reserve_tokens=0,
        tool_prompt_reserve_tokens=0, minimum_safety_margin_tokens=1024,
        minimum_reclaim_tokens=256, summarize_model=object(),
        archive_enabled=False,
    )
    original = [HumanMessage(content="must remain " * 1_200)]
    handler = AsyncMock(return_value=SimpleNamespace(result=[]))
    await middleware.awrap_model_call(
        ModelRequest(messages=original, model=model("cerebras-test")), handler,
    )
    delegated = handler.await_args.args[0]
    assert delegated.messages == original
    assert delegated.state["workerxy_context_compaction"]["applied"] is False
    assert delegated.state["workerxy_context_compaction"]["reason"] == "checkpoint_validation_failed"


@pytest.mark.asyncio
async def test_committed_generation_is_reused_and_only_new_history_triggers_next_compaction(monkeypatch):
    calls = []

    class PortableSummarizer:
        def __init__(self, **kwargs):
            pass

        async def abefore_model(self, state, runtime):
            calls.append(len(state["messages"]))
            return {
                "messages": [
                    RemoveMessage(id="__remove_all__"),
                    HumanMessage(content=portable_checkpoint(f"generation-{len(calls)}")),
                    state["messages"][-1],
                ]
            }

    monkeypatch.setattr(
        "custom_middleware.skill_pruning_middleware.SummarizationMiddleware",
        PortableSummarizer,
    )
    monkeypatch.setattr(
        "custom_middleware.context_management.resolve_model_context",
        lambda selected, fallback: (
            selected.model_name,
            "anthropic" if "anthropic" in selected.model_name else "cerebras",
            selected.model_name,
            False,
            8_192,
        ),
    )
    middleware = AdvancedContextMiddleware(
        max_tokens=8_192, strategy="hybrid", spill_trigger_ratio=.2,
        compact_trigger_ratio=.3, critical_ratio=.5, target_ratio=.2,
        output_reserve_tokens=256, reasoning_reserve_tokens=0,
        tool_prompt_reserve_tokens=0, minimum_safety_margin_tokens=1024,
        minimum_reclaim_tokens=256, summarize_model=object(),
        archive_enabled=False,
    )
    history = [
        HumanMessage(content="original objective " + "evidence " * 1_200),
        HumanMessage(content="recent instruction"),
    ]

    first_handler = AsyncMock(return_value=SimpleNamespace(result=[]))
    await middleware.awrap_model_call(
        ModelRequest(messages=history, model=model("cerebras-test")), first_handler,
    )
    first = first_handler.await_args.args[0]
    assert first.state["workerxy_context_compaction"]["generation"] == 1
    assert len(calls) == 1

    # The graph can present the original expanded state on its next internal
    # iteration. The committed checkpoint must be reused without summarizing it
    # again when no meaningful suffix was added.
    second_handler = AsyncMock(return_value=SimpleNamespace(result=[]))
    await middleware.awrap_model_call(
        ModelRequest(messages=history, model=model("anthropic-test")), second_handler,
    )
    second = second_handler.await_args.args[0]
    assert len(calls) == 1
    assert second.state["workerxy_context_lineage"]["checkpoint_applied"] is True
    assert "generation-1" in second.messages[0].content

    # Substantial genuinely-new history crosses pressure again and creates a
    # child generation rather than resummarizing the same source boundary.
    expanded = [
        *history,
        HumanMessage(content="new evidence " * 1_200),
        HumanMessage(content="continue using the new evidence"),
    ]
    third_handler = AsyncMock(return_value=SimpleNamespace(result=[]))
    await middleware.awrap_model_call(
        ModelRequest(messages=expanded, model=model("cerebras-test")), third_handler,
    )
    third = third_handler.await_args.args[0]
    assert len(calls) == 2
    assert third.state["workerxy_context_compaction"]["generation"] == 2
    assert third.state["workerxy_context_compaction"]["parent_generation"] == 1

    # A subagent/protected-prompt branch sharing the thread must never inherit
    # another branch's compacted checkpoint.
    branch_handler = AsyncMock(return_value=SimpleNamespace(result=[]))
    await middleware.awrap_model_call(
        ModelRequest(
            messages=history, model=model("cerebras-test"),
            system_message=SystemMessage(content="Different subagent contract"),
        ),
        branch_handler,
    )
    branch = branch_handler.await_args.args[0]
    assert len(calls) == 3
    assert branch.state["workerxy_context_lineage"]["checkpoint_applied"] is False
    assert branch.state["workerxy_context_compaction"]["generation"] == 1


@pytest.mark.asyncio
async def test_compaction_receipt_prevents_internal_tool_replay_but_not_new_turn(monkeypatch):
    class PortableSummarizer:
        def __init__(self, **kwargs):
            pass

        async def abefore_model(self, state, runtime):
            return {"messages": [
                RemoveMessage(id="__remove_all__"),
                HumanMessage(content=portable_checkpoint("receipt guard")),
            ]}

    monkeypatch.setattr(
        "custom_middleware.skill_pruning_middleware.SummarizationMiddleware",
        PortableSummarizer,
    )
    monkeypatch.setattr(
        "custom_middleware.context_management.resolve_model_context",
        lambda selected, fallback: ("cerebras-test", "cerebras", "cerebras-test", False, 8_192),
    )
    middleware = AdvancedContextMiddleware(
        max_tokens=8_192, strategy="hybrid", spill_trigger_ratio=.2,
        compact_trigger_ratio=.3, critical_ratio=.5, target_ratio=.2,
        output_reserve_tokens=256, reasoning_reserve_tokens=0,
        tool_prompt_reserve_tokens=0, minimum_safety_margin_tokens=1024,
        minimum_reclaim_tokens=256, summarize_model=object(), archive_enabled=False,
    )
    history = [
        HumanMessage(content="old evidence " * 1_200),
        AIMessage(content="", tool_calls=[{
            "name": "change_interface", "args": {"device": "edge-1", "enabled": True},
            "id": "call-original", "type": "tool_call",
        }]),
        ToolMessage(
            content="interface enabled", tool_call_id="call-original",
            name="change_interface", status="success",
        ),
    ]
    first_handler = AsyncMock(return_value=SimpleNamespace(result=[]))
    await middleware.awrap_model_call(
        ModelRequest(messages=history, model=model("cerebras-test")), first_handler,
    )

    recovered_handler = AsyncMock(return_value=SimpleNamespace(result=[]))
    await middleware.awrap_model_call(
        ModelRequest(messages=history, model=model("cerebras-test")), recovered_handler,
    )
    recovered = recovered_handler.await_args.args[0]
    assert recovered.state["workerxy_context_lineage"]["replay_guard_active"] is True
    execute = AsyncMock(return_value=ToolMessage(
        content="executed again", tool_call_id="call-retry", name="change_interface",
    ))
    replayed = await middleware.awrap_tool_call(SimpleNamespace(
        state=recovered.state,
        tool_call={
            "name": "change_interface", "args": {"enabled": True, "device": "edge-1"},
            "id": "call-retry",
        },
        tool=SimpleNamespace(name="change_interface"),
    ), execute)
    execute.assert_not_awaited()
    assert replayed.content == "interface enabled"
    assert replayed.additional_kwargs["workerxy_checkpoint_replay"] is True

    next_turn_handler = AsyncMock(return_value=SimpleNamespace(result=[]))
    await middleware.awrap_model_call(ModelRequest(
        messages=[*history, HumanMessage(content="Repeat that action after checking current state")],
        model=model("cerebras-test"),
    ), next_turn_handler)
    next_turn = next_turn_handler.await_args.args[0]
    assert next_turn.state["workerxy_context_lineage"]["replay_guard_active"] is False


def test_real_agent_tool_loop_summarizes_expanded_history_only_once(monkeypatch):
    class RecordingFake(FakeMessagesListChatModel):
        _seen_input_chars: list[int] = PrivateAttr(default_factory=list)

        def bind_tools(self, tools, **kwargs):
            return self

        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            self._seen_input_chars.append(sum(len(str(item.content)) for item in messages))
            return super()._generate(messages, stop, run_manager, **kwargs)

    @tool
    def bounded_observation(value: str) -> str:
        """Return a deterministic bounded test observation."""
        return "observed"

    selected = RecordingFake(responses=[
        AIMessage(content="", tool_calls=[{
            "name": "bounded_observation", "args": {"value": "x"},
            "id": "call-1", "type": "tool_call",
        }]),
        AIMessage(content="done"),
    ])
    summarizer = RecordingFake(responses=[AIMessage(content=portable_checkpoint("tool-loop"))])
    monkeypatch.setattr(
        "custom_middleware.context_management.resolve_model_context",
        lambda selected_model, fallback: (
            "cerebras-integration", "cerebras", "fake", False, 8_192,
        ),
    )
    middleware = AdvancedContextMiddleware(
        max_tokens=8_192, strategy="hybrid", spill_trigger_ratio=.2,
        compact_trigger_ratio=.3, critical_ratio=.5, target_ratio=.2,
        output_reserve_tokens=256, reasoning_reserve_tokens=0,
        tool_prompt_reserve_tokens=0, minimum_safety_margin_tokens=1024,
        minimum_reclaim_tokens=256, summarize_model=summarizer,
        archive_enabled=False,
    )
    agent = create_agent(selected, tools=[bounded_observation], middleware=[middleware])
    result = agent.invoke(
        {"messages": [
            HumanMessage(content="objective " + "evidence " * 1_400),
            HumanMessage(content="continue"),
        ]},
        config={"configurable": {"thread_id": "integration:context"}},
    )

    assert len(selected._seen_input_chars) == 2  # tool request, then final response
    assert len(summarizer._seen_input_chars) == 1
    assert middleware.last_compaction["generation"] == 1
    assert middleware.last_compaction["parent_generation"] == 0
    assert result["messages"][-1].content == "done"


@pytest.mark.asyncio
async def test_durable_generation_is_recovered_by_new_middleware_instance(monkeypatch, tmp_path):
    calls = []

    class PortableSummarizer:
        def __init__(self, **kwargs):
            pass

        async def abefore_model(self, state, runtime):
            calls.append(1)
            return {"messages": [
                RemoveMessage(id="__remove_all__"),
                HumanMessage(content=portable_checkpoint("durable objective")),
                state["messages"][-1],
            ]}

    monkeypatch.setenv(
        "WORKERXY_CONTEXT_ARCHIVE_KEY",
        "durable-test-context-key-that-is-longer-than-thirty-two-bytes",
    )
    monkeypatch.setenv("WORKERXY_CONTEXT_ARCHIVE_DB", str(tmp_path / "durable.db"))
    monkeypatch.setattr(
        "custom_middleware.skill_pruning_middleware.SummarizationMiddleware",
        PortableSummarizer,
    )
    monkeypatch.setattr(
        "custom_middleware.context_management.resolve_model_context",
        lambda selected, fallback: ("cerebras-test", "cerebras", "cerebras-test", False, 8_192),
    )

    def new_middleware():
        return AdvancedContextMiddleware(
            max_tokens=8_192, strategy="hybrid", spill_trigger_ratio=.2,
            compact_trigger_ratio=.3, critical_ratio=.5, target_ratio=.2,
            output_reserve_tokens=256, reasoning_reserve_tokens=0,
            tool_prompt_reserve_tokens=0, minimum_safety_margin_tokens=1024,
            minimum_reclaim_tokens=256, summarize_model=object(),
        )

    history = [
        HumanMessage(content="restart-safe evidence " * 1_000),
        HumanMessage(content="continue"),
    ]
    first = new_middleware()
    first_handler = AsyncMock(return_value=SimpleNamespace(result=[]))
    await first.awrap_model_call(
        ModelRequest(messages=history, model=model("cerebras-test"), state={"session_id": "durable-session"}),
        first_handler,
    )
    committed = first_handler.await_args.args[0]
    assert committed.state["workerxy_context_compaction"]["durable"] is True
    assert committed.state["workerxy_context_compaction"]["generation"] == 1
    assert committed.state["workerxy_context_compaction"]["segment_id"].startswith("ctxseg-")
    assert len(calls) == 1

    restarted = new_middleware()
    restarted_handler = AsyncMock(return_value=SimpleNamespace(result=[]))
    await restarted.awrap_model_call(
        ModelRequest(messages=history, model=model("cerebras-test"), state={"session_id": "durable-session"}),
        restarted_handler,
    )
    recovered = restarted_handler.await_args.args[0]
    assert recovered.state["workerxy_context_lineage"]["checkpoint_applied"] is True
    assert recovered.state["workerxy_context_lineage"]["durable_checkpoint"] is True
    assert "durable objective" in recovered.messages[0].content
    assert len(calls) == 1
