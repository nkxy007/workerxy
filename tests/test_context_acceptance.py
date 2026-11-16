"""11.15.6 final-boundary and repeated-generation acceptance regressions."""
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from langchain.agents.middleware import ModelRequest
from langchain_core.messages import HumanMessage, SystemMessage, RemoveMessage

from custom_middleware.skill_pruning_middleware import AdvancedContextMiddleware
from custom_middleware.context_management import ContextBudgetExceeded, ContextPolicy, calculate_context_budget


def middleware(**changes):
    return AdvancedContextMiddleware(max_tokens=8192, strategy='local',
        spill_trigger_ratio=.2, compact_trigger_ratio=.3, critical_ratio=.5,
        target_ratio=.2, output_reserve_tokens=256, reasoning_reserve_tokens=0,
        tool_prompt_reserve_tokens=0, minimum_safety_margin_tokens=1024,
        minimum_reclaim_tokens=256, archive_enabled=False, **changes)


@pytest.fixture
def small_window(monkeypatch):
    monkeypatch.setattr('custom_middleware.context_management.resolve_model_context',
        lambda selected, fallback: ('selected-test', 'anthropic', 'selected-test', False, 8192))


@pytest.mark.parametrize('synchronous', [False, True])
@pytest.mark.parametrize('failure', ['missing', 'invalid', 'exception', 'ineffective'])
@pytest.mark.asyncio
async def test_over_budget_request_is_never_dispatched_after_failed_compaction(small_window, monkeypatch, synchronous, failure):
    class Summarizer:
        def __init__(self, **kwargs): pass
        def before_model(self, state, runtime):
            if failure == 'exception': raise RuntimeError('fixture failure')
            messages = state['messages'] if failure == 'ineffective' else [HumanMessage(content='invalid checkpoint')]
            return {'messages': [RemoveMessage(id='__remove_all__'), *messages]}
        async def abefore_model(self, state, runtime): return self.before_model(state, runtime)
    monkeypatch.setattr('custom_middleware.skill_pruning_middleware.SummarizationMiddleware', Summarizer)
    subject = middleware(summarize_model=None if failure == 'missing' else object())
    request = ModelRequest(model=SimpleNamespace(model_name='selected-test'),
        messages=[HumanMessage(content='sensitive evidence ' * 5000), HumanMessage(content='continue')])
    handler = MagicMock() if synchronous else AsyncMock()
    with pytest.raises(ContextBudgetExceeded, match='safe input budget'):
        if synchronous: subject.wrap_model_call(request, handler)
        else: await subject.awrap_model_call(request, handler)
    handler.assert_not_called()


@pytest.mark.asyncio
async def test_protected_prompt_and_tool_overhead_cannot_be_hidden_by_a_short_summary(small_window, monkeypatch):
    class Summarizer:
        def __init__(self, **kwargs): pass
        async def abefore_model(self, state, runtime):
            text = 'Objective\nDiagnose\nConstraints\nRead only\nVerified findings\nUnknown\nCompleted actions\nNone\nFailed attempts\nNone\nPending actions\nWait\nEvidence references\nNone'
            return {'messages': [RemoveMessage(id='__remove_all__'), HumanMessage(content=text)]}
    monkeypatch.setattr('custom_middleware.skill_pruning_middleware.SummarizationMiddleware', Summarizer)
    subject = middleware(summarize_model=object())
    handler = AsyncMock()
    request = ModelRequest(model=SimpleNamespace(model_name='selected-test'),
        system_message=SystemMessage(content='protected prompt ' * 5000),
        messages=[HumanMessage(content='evidence ' * 5000)])
    with pytest.raises(ContextBudgetExceeded, match='safe input budget'):
        await subject.awrap_model_call(request, handler)
    handler.assert_not_called()


@pytest.mark.asyncio
async def test_failure_under_budget_can_still_reach_catalog_fail_open(small_window, monkeypatch):
    subject = middleware(summarize_model=None)
    handler = AsyncMock(return_value=SimpleNamespace(result=[]))
    request = ModelRequest(model=SimpleNamespace(model_name='selected-test'),
        messages=[HumanMessage(content='bounded evidence ' * 700)])
    await subject.awrap_model_call(request, handler)
    handler.assert_awaited_once()


@pytest.mark.parametrize('synchronous', [False, True])
@pytest.mark.asyncio
async def test_disabled_feature_preserves_legacy_dispatch_even_above_new_budget(small_window, synchronous):
    subject = AdvancedContextMiddleware(max_tokens=8192, summarize_model=None)
    request = ModelRequest(model=SimpleNamespace(model_name='selected-test'),
        messages=[HumanMessage(content='legacy context ' * 5000)])
    handler = MagicMock(return_value=SimpleNamespace(result=[])) if synchronous else AsyncMock(return_value=SimpleNamespace(result=[]))
    if synchronous: subject.wrap_model_call(request, handler)
    else: await subject.awrap_model_call(request, handler)
    assert handler.call_args.args[0].messages == request.messages
    assert 'workerxy_context_final_budget' not in (handler.call_args.args[0].state or {})


@pytest.mark.parametrize('synchronous', [False, True])
@pytest.mark.asyncio
async def test_portable_checkpoint_redacts_secrets_before_dispatch_not_only_on_disk(small_window, monkeypatch, synchronous):
    class Summarizer:
        def __init__(self, **kwargs): pass
        def before_model(self, state, runtime):
            text = 'Objective\nInspect\nConstraints\nRead only\nVerified findings\nUnknown\nCompleted actions\nNone\nFailed attempts\nNone\nPending actions\nWait\nEvidence references\npassword=SUMMARY_SECRET_CANARY'
            return {'messages':[RemoveMessage(id='__remove_all__'),HumanMessage(content=text)]}
        async def abefore_model(self, state, runtime): return self.before_model(state, runtime)
    monkeypatch.setattr('custom_middleware.skill_pruning_middleware.SummarizationMiddleware', Summarizer)
    subject = middleware(summarize_model=object())
    request = ModelRequest(model=SimpleNamespace(model_name='selected-test'),
        messages=[HumanMessage(content='old diagnostic evidence ' * 1500)])
    handler = MagicMock(return_value=SimpleNamespace(result=[])) if synchronous else AsyncMock(return_value=SimpleNamespace(result=[]))
    if synchronous: subject.wrap_model_call(request, handler)
    else: await subject.awrap_model_call(request, handler)
    assert 'SUMMARY_SECRET_CANARY' not in str(handler.call_args.args[0].messages)
    assert 'REDACTED' in str(handler.call_args.args[0].messages)
    assert 'SUMMARY_SECRET_CANARY' not in str(subject._compaction_generations)


def test_budget_properties_hold_across_selected_windows_and_provider_families(monkeypatch):
    import random
    rng = random.Random(11156)
    for provider in ('openai', 'anthropic', 'google_genai', 'ollama', 'openai_compatible'):
        for _ in range(20):
            window = rng.choice((8192, 16384, 32768, 64000, 128000))
            monkeypatch.setattr('custom_middleware.context_management.resolve_model_context',
                lambda selected, fallback, p=provider, w=window: ('property', p, 'property', p == 'openai', w))
            messages = [HumanMessage(content='diagnostic ' * rng.randrange(1, 5000))]
            tools = [{'name':'read_status','description':'schema ' * rng.randrange(1, 1000)}]
            arguments = dict(model=SimpleNamespace(model_name='property'), system_message=SystemMessage(content='protected'),
                tools=tools, policy=ContextPolicy(), legacy_max_tokens=999999)
            first = calculate_context_budget(messages=messages, **arguments)
            later = calculate_context_budget(messages=[*messages, HumanMessage(content='additional evidence ' * 50)], **arguments)
            assert first.model_window_tokens == window
            assert first.estimated_input_tokens == first.message_tokens + first.protected_prompt_tokens + first.tool_schema_tokens
            assert first.fits == (first.estimated_input_tokens <= first.usable_input_tokens)
            assert later.estimated_input_tokens >= first.estimated_input_tokens
            assert later.usable_input_tokens == first.usable_input_tokens
            assert not (not first.fits and later.fits)
