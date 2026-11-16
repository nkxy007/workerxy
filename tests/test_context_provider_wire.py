"""Actual OpenAI SDK/ChatOpenAI wire contract with an offline HTTP transport."""
import json
import httpx
import pytest
from langchain.agents.middleware import ModelRequest
from langchain_core.messages import HumanMessage
from langchain_openai import ChatOpenAI

from custom_middleware.skill_pruning_middleware import AdvancedContextMiddleware
from custom_middleware.context_evidence import NOTEBOOK_MARKER, attach_notebook, notebook_entries


@pytest.mark.asyncio
@pytest.mark.parametrize('streaming', [False, True])
@pytest.mark.parametrize('mode', ['stateless_compaction', 'previous_response_id'])
@pytest.mark.parametrize('with_notebook', [False, True])
async def test_sdk_compact_and_automatic_stream_preserve_opaque_items(monkeypatch, streaming, mode, with_notebook):
    opaque = {'type':'compaction','id':'cmp-fixture','encrypted_content':'opaque-exact-byte-payload'}
    sent = []
    response = {'id':'resp-fixture','object':'response','created_at':0,'model':'gpt-test',
        'status':'completed','output':[opaque], 'error':None, 'incomplete_details':None,
        'usage':{'input_tokens':100,'output_tokens':10,'total_tokens':110,
            'input_tokens_details':{'cached_tokens':0},'output_tokens_details':{'reasoning_tokens':0}}}
    async def respond(request):
        body = json.loads(request.content)
        sent.append((request.url.path, body))
        if request.url.path.endswith('/compact'):
            return httpx.Response(200, json={**response,'id':'compacted-fixture','object':'response.compaction'})
        if body.get('stream'):
            events = [{'type':'response.created','sequence_number':0,'response':response},
                {'type':'response.output_item.done','sequence_number':1,'output_index':0,'item':opaque},
                {'type':'response.completed','sequence_number':2,'response':response}]
            data = ''.join('event: '+e['type']+'\ndata: '+json.dumps(e)+'\n\n' for e in events)
            return httpx.Response(200, text=data, headers={'content-type':'text/event-stream'})
        return httpx.Response(200, json=response)
    monkeypatch.setattr('custom_middleware.context_management.resolve_model_context',
        lambda selected,fallback: ('gpt-test','openai','gpt-test',True,8192))
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        model = ChatOpenAI(model='gpt-test',api_key='fixture-not-a-real-key',use_responses_api=True,
            http_async_client=client, max_retries=0, output_version='responses/v1')
        subject = AdvancedContextMiddleware(max_tokens=8192,strategy='provider_native_preferred',
            archive_enabled=False,summarize_model=None,openai_state_mode=mode)
        messages = [HumanMessage(content='synthetic portable checkpoint')]
        if with_notebook:
            messages = attach_notebook(messages, [{'evidence_id':'ctxseg-synthetic:1:0',
                'segment_id':'ctxseg-synthetic', 'device':'edge-a', 'command':'show interfaces'}],
                segment_id='ctxseg-synthetic', archived_at='2026-11-15T01:00:00Z')
        request, budget = subject._calculate_budget(ModelRequest(model=model,messages=messages))
        compacted = await subject._standalone_compact_async(request, budget)
        assert any(message.content == [opaque] for message in compacted.messages)
        if with_notebook:
            assert notebook_entries(compacted.messages)[0]['evidence_id'] == 'ctxseg-synthetic:1:0'
        # Standalone compaction is always stateless; thread mode applies to the
        # subsequent automatic Responses request only.
        assert compacted.model_settings['store'] is False
        automatic = subject._configure_native_request(compacted, budget)
        if streaming:
            chunks = [chunk async for chunk in automatic.model.astream(automatic.messages, **automatic.model_settings)]
            assert any(isinstance(c,dict) and c.get('encrypted_content') == opaque['encrypted_content']
                for chunk in chunks for c in chunk.content if isinstance(chunk.content,list))
        else:
            message = await automatic.model.ainvoke(automatic.messages, **automatic.model_settings)
            assert any(c.get('encrypted_content') == opaque['encrypted_content'] for c in message.content)
    assert sent[0][0].endswith('/responses/compact')
    assert 'previous_response_id' not in sent[0][1]
    payload = sent[1][1]
    assert opaque in payload['input']
    assert payload['context_management'][0]['type'] == 'compaction'
    assert payload['context_management'][0]['compact_threshold'] >= 1000
    assert payload['store'] is (mode == 'previous_response_id')
    if with_notebook:
        assert NOTEBOOK_MARKER in json.dumps(payload['input'])
