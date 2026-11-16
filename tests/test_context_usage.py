"""Vendor-neutral same-request token feedback and conservative calibration."""
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock,MagicMock

import pytest
import yaml
from langchain.agents.middleware import ModelRequest
from langchain_core.messages import AIMessage,AIMessageChunk,HumanMessage,RemoveMessage

from custom_middleware.context_archive import DurableContextArchive
from custom_middleware.context_management import ContextPolicy,calculate_context_budget,apply_context_correction
from custom_middleware.context_usage import UsageFeedback,input_usage,profile,MAX_SAMPLES,MIN_SAMPLES
from custom_middleware.skill_pruning_middleware import AdvancedContextMiddleware

PROVIDERS=('openai','anthropic','google_genai','groq','cerebras','deepseek','xai','ollama','airgap','llm_proxy')
SECRET='context-usage-test-key-at-least-thirty-two-characters'


def answer(tokens=1100,*,metadata=None,normalized=True,id=None):
    return AIMessage(content='PRIVATE_RESPONSE_CANARY',response_metadata=metadata or {},id=id,
        usage_metadata={'input_tokens':tokens,'output_tokens':20,'total_tokens':tokens+20,
            'input_token_details':{'cache_read':700},'output_token_details':{'reasoning':10}} if normalized else None)


@pytest.mark.parametrize('provider',PROVIDERS)
def test_standard_usage_is_total_input_for_every_factory_provider(provider):
    assert input_usage(SimpleNamespace(result=[answer()]),provider)==(1100,'matched','normalized')


@pytest.mark.parametrize('provider,metadata,expected',[
    ('openai',{'token_usage':{'prompt_tokens':1100,'completion_tokens':20,'prompt_tokens_details':{'cached_tokens':700}}},1100),
    ('openai',{'usage':{'input_tokens':1100,'input_tokens_details':{'cached_tokens':700}}},1100),
    ('anthropic',{'usage':{'input_tokens':100,'cache_read_input_tokens':700,'cache_creation_input_tokens':300}},1100),
    ('google_genai',{'usageMetadata':{'promptTokenCount':1100,'cachedContentTokenCount':700,'thoughtsTokenCount':50}},1100),
    ('google_genai',{'usage_metadata':{'prompt_token_count':1100,'cached_content_token_count':700}},1100),
    ('ollama',{'prompt_eval_count':1100,'eval_count':20},1100),
    *[(p,{'token_usage':{'prompt_tokens':1100,'completion_tokens':20}},1100) for p in ('groq','cerebras','deepseek','xai','llm_proxy','airgap')],
])
def test_verified_raw_usage_shapes_do_not_add_output_or_double_count_cache(provider,metadata,expected):
    assert input_usage(answer(metadata=metadata,normalized=False),provider)[0]==expected


def test_normalized_anthropic_usage_includes_cache_and_agrees_with_raw():
    metadata={'usage':{'input_tokens':100,'cache_read_input_tokens':700,'cache_creation_input_tokens':300}}
    assert input_usage(answer(metadata=metadata),'anthropic')==(1100,'matched','normalized')
    assert input_usage(answer(metadata={'token_usage':{'prompt_tokens':900}}),'openai')[1]=='conflicting_usage'


@pytest.mark.parametrize('invalid',[True,-1,'1100',float('nan'),float('inf')])
def test_malformed_usage_is_never_a_calibration_sample(invalid):
    message=AIMessage.model_construct(content='',response_metadata={},usage_metadata={'input_tokens':invalid})
    assert input_usage(message,'openai')[1]=='invalid_usage'


def test_chunks_multiple_results_and_missing_usage_are_not_cumulative_samples():
    assert input_usage(AIMessageChunk(content='',usage_metadata={'input_tokens':1000,'output_tokens':0,'total_tokens':1000}),'openai')[1]=='missing_usage'
    assert input_usage(SimpleNamespace(result=[answer(),answer()]),'openai')[1]=='missing_usage'
    assert input_usage(answer(normalized=False),'openai')[1]=='missing_usage'


def feedback(tmp_path,persistent):
    archive=DurableContextArchive(secret=SECRET,path=tmp_path/'usage'/'context.db') if persistent else None
    return UsageFeedback(archive)


def sample(store,index,*,scope='thread:alice:mission:branch:main',fingerprint='profile',status='matched',actual=1100,base=1024):
    return store.record(sample_id=str(index),scope_key=scope,fingerprint=fingerprint,
        base_input=base,calibrated_input=base,reported_input=actual,status=status,source='normalized')


@pytest.mark.parametrize('persistent',[False,True])
def test_warmup_upward_only_no_feedback_loop_missing_usage_and_bounds(tmp_path,persistent):
    store=feedback(tmp_path,persistent)
    for i in range(MIN_SAMPLES-1):
        sample(store,i,base=10000,actual=10600)
    assert store.correction('thread:alice:mission:branch:main','profile','plain',20000)[0]==0
    sample(store,MIN_SAMPLES-1,base=10000,actual=10600)
    correction=store.correction('thread:alice:mission:branch:main','profile','plain',20000)[0]
    assert 1200<=correction<=1201
    assert store.correction('thread:bob:mission:branch:main','profile','plain',20000)[0]==0
    assert store.correction('thread:alice:mission:branch:other','profile','plain',20000)[0]==0
    assert store.correction('thread:alice:mission:branch:main','another-model','plain',20000)[0]==0
    for i in range(80):
        sample(store,'missing-'+str(i),status='missing_usage',actual=None,base=10000)
    assert store.correction('thread:alice:mission:branch:main','profile','plain',20000)[0]==correction
    assert sample(store,'outlier',base=10000,actual=900000)=='outside_calibration_bounds'
    assert store.correction('thread:alice:mission:branch:main','profile','opaque_context',20000)[0]==0
    if persistent:
        assert UsageFeedback(store.archive).correction('thread:alice:mission:branch:main','profile','plain',20000)[0]==correction
        with store.archive._connect() as db:
            assert db.execute('SELECT count(*) FROM context_usage_samples').fetchone()[0]<=2*MAX_SAMPLES
        store.archive.delete_thread('thread:alice:mission')
        assert store.correction('thread:alice:mission:branch:main','profile','plain',20000)[0]==0


def test_duplicate_samples_and_overestimates_do_not_lower_baseline(tmp_path):
    store=feedback(tmp_path,True)
    for _ in range(10): sample(store,'same-response')
    assert store.correction('thread:alice:mission:branch:main','profile','plain',10000)[1]==1
    for i in range(5): sample(store,i,base=10000,actual=9000)
    assert store.correction('thread:alice:mission:branch:main','profile','plain',10000)[0]==0


def test_profiles_isolate_models_endpoints_tools_and_noncomparable_modes():
    budget=SimpleNamespace(provider='openai',model_registry_key='test',api_model_name='test',use_responses_api=True)
    request=ModelRequest(model=SimpleNamespace(model_name='test'),messages=[HumanMessage(content='text')],tools=[])
    original,mode=profile(request,budget)
    assert mode=='plain'
    assert profile(request.override(model=SimpleNamespace(model_name='test',base_url='https://another-endpoint.invalid')),budget)[0]!=original
    assert profile(request.override(tools=[{'name':'read','parameters':{'type':'object'}}]),budget)[0]!=original
    for settings in ({'previous_response_id':'private-id'},{'context_management':[{'type':'compaction'}]},
            {'truncation':'auto'},{'cached_content':'private-cache'}):
        assert profile(request.override(model_settings=settings),budget)[1]!='plain'
    for block in ({'type':'compaction','encrypted_content':'PRIVATE_OPAQUE'}, {'type':'image_url','image_url':{'url':'PRIVATE_IMAGE'}}):
        assert profile(request.override(messages=[HumanMessage(content=[block])]),budget)[1]!='plain'
    base=SimpleNamespace(model_name='test')
    inner=SimpleNamespace(bound=base,kwargs={'previous_response_id':None})
    outer=SimpleNamespace(bound=inner,kwargs={'previous_response_id':'PRIVATE_RESPONSE_ID'})
    assert profile(request.override(model=outer),budget)[1]=='server_history'
    assert profile(request.override(model=SimpleNamespace(model_name='test',extra_body={'previous_response_id':'PRIVATE_RESPONSE_ID'})),budget)[1]=='server_history'


def test_every_builtin_registry_entry_supports_normalized_usage_and_distinct_profiles():
    entries=yaml.safe_load((Path(__file__).parents[1]/'config/model_registry.yaml').read_text())['models']
    fingerprints=[]
    for name,entry in entries.items():
        assert entry['provider'] in PROVIDERS
        request=ModelRequest(model=SimpleNamespace(model_name=entry['api_model_name']),messages=[HumanMessage(content='text')])
        budget=SimpleNamespace(provider=entry['provider'],model_registry_key=name,
            api_model_name=entry['api_model_name'],use_responses_api=entry.get('use_responses_api',False))
        fingerprint,mode=profile(request,budget)
        assert mode=='plain'
        assert input_usage(answer(),entry['provider'])[0]==1100
        fingerprints.append(fingerprint)
    assert len(set(fingerprints))==len(entries)


@pytest.mark.parametrize('synchronous',[True,False])
@pytest.mark.asyncio
async def test_calibration_triggers_near_threshold_compaction_and_pairs_final_input(tmp_path,monkeypatch,synchronous):
    checkpoint='Objective\nInspect\nConstraints\nRead only\nVerified findings\nUnknown\nCompleted actions\nNone\nFailed attempts\nNone\nPending actions\nWait\nEvidence references\nNone'
    class Summarizer:
        def __init__(self,**kwargs): pass
        def before_model(self,state,runtime): return {'messages':[RemoveMessage(id='__remove_all__'),HumanMessage(content=checkpoint)]}
        async def abefore_model(self,state,runtime): return self.before_model(state,runtime)
    monkeypatch.setattr('custom_middleware.skill_pruning_middleware.SummarizationMiddleware',Summarizer)
    monkeypatch.setattr('custom_middleware.context_management.resolve_model_context',
        lambda selected,fallback:('test','openai','test',False,200000))
    monkeypatch.setenv('WORKERXY_CONTEXT_ARCHIVE_KEY',SECRET)
    monkeypatch.setenv('WORKERXY_CONTEXT_ARCHIVE_DB',str(tmp_path/'usage'/'context.db'))
    subject=AdvancedContextMiddleware(max_tokens=128000,strategy='local',summarize_model=object(),
        spill_trigger_ratio=.35,compact_trigger_ratio=.45,critical_ratio=.6,target_ratio=.3,minimum_reclaim_tokens=256)
    request=ModelRequest(model=SimpleNamespace(model_name='test'),messages=[HumanMessage(content='x'*313200)],state={'session_id':'test-session'})
    seen=[]
    def respond(effective):
        budget=effective.state['workerxy_context_final_budget'];seen.append(budget)
        reported=int(budget['base_estimated_input_tokens']*1.06)
        return SimpleNamespace(result=[answer(reported,id=f'response-{len(seen)}')])
    handler=MagicMock(side_effect=respond) if synchronous else AsyncMock(side_effect=respond)
    for _ in range(MIN_SAMPLES+1):
        if synchronous: subject.wrap_model_call(request,handler)
        else: await subject.awrap_model_call(request,handler)
    assert all(b['zone']=='spill' and b['calibration_tokens']==0 for b in seen[:MIN_SAMPLES])
    assert subject.last_compaction['applied'] and subject.last_compaction['generation']==1
    assert subject.last_compaction['before_tokens']>78000
    assert seen[-1]['base_estimated_input_tokens']<1024  # Final compacted request, not old history.
    with subject.context_archive._connect() as db:
        row=db.execute('SELECT base_input,reported_input,status FROM context_usage_samples ORDER BY recorded_at DESC LIMIT 1').fetchone()
    assert row['base_input']==seen[-1]['base_estimated_input_tokens']
    assert row['reported_input']==int(row['base_input']*1.06)
    assert row['status']=='insufficient_size'


def test_correction_never_changes_reserves_or_compounds_itself(monkeypatch):
    monkeypatch.setattr('custom_middleware.context_management.resolve_model_context',lambda *a:('test','openai','test',False,200000))
    policy=ContextPolicy()
    budget=calculate_context_budget(model=SimpleNamespace(model_name='test'),messages=[HumanMessage(content='x'*6000)],
        system_message=None,tools=[],policy=policy,legacy_max_tokens=128000)
    adjusted=apply_context_correction(budget,policy,100,5,'calibrated')
    assert apply_context_correction(adjusted,policy,100,5,'calibrated')==adjusted
    assert adjusted.estimated_input_tokens==budget.estimated_input_tokens+100
    for key in ('usable_input_tokens','output_reserve_tokens','reasoning_reserve_tokens','safety_margin_tokens','compact_threshold_tokens'):
        assert getattr(adjusted,key)==getattr(budget,key)


@pytest.mark.parametrize('synchronous',[True,False])
@pytest.mark.asyncio
async def test_feedback_failures_never_retry_model_or_change_response(monkeypatch,synchronous):
    monkeypatch.setattr('custom_middleware.context_management.resolve_model_context',lambda *a:('test','openai','test',False,8192))
    subject=AdvancedContextMiddleware(max_tokens=8192,strategy='local',archive_enabled=False,summarize_model=None,
        output_reserve_tokens=256,reasoning_reserve_tokens=0,tool_prompt_reserve_tokens=0,minimum_safety_margin_tokens=1024)
    response=SimpleNamespace(result=[answer(1200)])
    handler=MagicMock(return_value=response) if synchronous else AsyncMock(return_value=response)
    monkeypatch.setattr(subject._usage_feedback,'record',lambda **kwargs: (_ for _ in ()).throw(OSError('PRIVATE_EXCEPTION_CANARY')))
    request=ModelRequest(model=SimpleNamespace(model_name='test'),messages=[HumanMessage(content='x'*4500)],state={'session_id':'usage-test'})
    result=subject.wrap_model_call(request,handler) if synchronous else await subject.awrap_model_call(request,handler)
    assert result is response and handler.call_count==1


def test_busy_feedback_store_is_bounded_and_contains_no_content(tmp_path):
    import sqlite3
    import time
    store=feedback(tmp_path,True)
    with sqlite3.connect(store.archive.path,isolation_level=None) as connection:
        connection.execute('BEGIN IMMEDIATE')
        started=time.monotonic()
        with pytest.raises(sqlite3.OperationalError): sample(store,'blocked')
        assert time.monotonic()-started<1  # No 30-second archive timeout or provider retry.
        connection.execute('ROLLBACK')
    sample(store,'observed')
    with store.archive._connect() as connection:
        value=[dict(row) for row in connection.execute('SELECT * FROM context_usage_samples')]
    assert 'PRIVATE_RESPONSE_CANARY' not in json.dumps(value)
    assert 'PRIVATE_EXCEPTION_CANARY' not in json.dumps(value)


def test_disabled_legacy_mode_does_not_collect_or_apply_feedback():
    subject=AdvancedContextMiddleware(max_tokens=8192,summarize_model=None)
    response=SimpleNamespace(result=[answer()])
    request=ModelRequest(model=SimpleNamespace(model_name='test'),messages=[HumanMessage(content='hello')])
    assert subject.wrap_model_call(request,lambda req:response) is response
    assert not subject._usage_feedback._memory


@pytest.mark.parametrize('kind',['opaque','wrong_model','unknown_router'])
def test_noncomparable_replies_never_train_a_profile(monkeypatch,kind):
    monkeypatch.setattr('custom_middleware.context_management.resolve_model_context',lambda *a:('test','openai','test',False,8192))
    subject=AdvancedContextMiddleware(max_tokens=8192,strategy='local',archive_enabled=False,summarize_model=None,
        output_reserve_tokens=256,reasoning_reserve_tokens=0,tool_prompt_reserve_tokens=0,minimum_safety_margin_tokens=1024)
    model=type('RouterAwareLLM',(),{'model_name':'test'})() if kind=='unknown_router' else SimpleNamespace(model_name='test')
    request=ModelRequest(model=model,messages=[HumanMessage(content='x'*4500)],state={'session_id':'test-session'})
    if kind=='opaque':
        request=request.override(model_settings={'previous_response_id':'PRIVATE_RESPONSE_ID'})
    seen=[]
    for index in range(MIN_SAMPLES+2):
        response=SimpleNamespace(result=[answer(1250,id=f'response-{index}',metadata={'model_name':'different-model'} if kind=='wrong_model' else {})])
        subject.wrap_model_call(request,lambda req:seen.append(req.state['workerxy_context_final_budget']) or response)
    assert all(budget['calibration_tokens']==0 for budget in seen)
    records=[row for rows in subject._usage_feedback._memory.values() for row in rows]
    assert records and all(row['status']!='matched' for row in records)


def test_copied_responses_are_deduplicated_and_scoped(monkeypatch):
    monkeypatch.setattr('custom_middleware.context_management.resolve_model_context',lambda *a:('test','openai','test',False,8192))
    subject=AdvancedContextMiddleware(max_tokens=8192,strategy='local',archive_enabled=False,summarize_model=None,
        output_reserve_tokens=256,reasoning_reserve_tokens=0,tool_prompt_reserve_tokens=0,minimum_safety_margin_tokens=1024)
    request=ModelRequest(model=SimpleNamespace(model_name='test'),messages=[HumanMessage(content='x'*4500)],state={'session_id':'alice-session'})
    for _ in range(10):
        subject.wrap_model_call(request,lambda req:SimpleNamespace(result=[answer(1250,id='PRIVATE_PROVIDER_RESPONSE_ID')]))
    records=[row for rows in subject._usage_feedback._memory.values() for row in rows]
    assert len(records)==1
    assert 'PRIVATE_PROVIDER_RESPONSE_ID' not in str(records)
    effective=subject._require_safe_budget(subject._prepare_model_request(request.override(state={'session_id':'bob-session'})))
    assert effective.state['workerxy_context_final_budget']['calibration_sample_count']==0
