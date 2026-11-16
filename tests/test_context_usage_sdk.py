"""Actual installed adapter conversion/stream contracts, entirely offline."""
import json
import httpx
import pytest
from langchain_core.messages import HumanMessage

from custom_middleware.context_usage import input_usage,adapter_provider


CHAT={'id':'chat-fixture','object':'chat.completion','created':0,'model':'test-model',
    'choices':[{'index':0,'message':{'role':'assistant','content':'done'},'finish_reason':'stop'}],
    'usage':{'prompt_tokens':1100,'completion_tokens':20,'total_tokens':1120,
        'prompt_tokens_details':{'cached_tokens':700}}}


@pytest.mark.parametrize('module,klass,provider',[
    ('langchain_openai','ChatOpenAI','openai'),('langchain_deepseek','ChatDeepSeek','deepseek'),
    ('langchain_groq','ChatGroq','groq'),('langchain_cerebras','ChatCerebras','cerebras'),
    ('langchain_xai','ChatXAI','xai')])
def test_real_compatible_sdk_results_preserve_total_input(module,klass,provider):
    package=pytest.importorskip(module)
    model=getattr(package,klass)(model='test-model',api_key='synthetic-not-a-real-key',max_retries=0)
    result=model._create_chat_result(CHAT,{'model':'test-model'}) if provider=='groq' else model._create_chat_result(CHAT)
    message=result.generations[0].message
    assert input_usage(message,provider)[0]==1100


@pytest.mark.parametrize('streaming',[False,True])
@pytest.mark.parametrize('provider',['openai','airgap','llm_proxy'])
def test_real_chat_sdk_stream_aggregates_one_final_usage_without_changing_request(provider,streaming):
    from langchain_openai import ChatOpenAI
    sent=[]
    def respond(request):
        body=json.loads(request.content);sent.append(body)
        if not body.get('stream'):
            return httpx.Response(200,json=CHAT)
        events=[{'id':'chat-fixture','object':'chat.completion.chunk','created':0,'model':'test-model',
            'choices':[{'index':0,'delta':{'role':'assistant','content':'done'},'finish_reason':None}]},
            {'id':'chat-fixture','object':'chat.completion.chunk','created':0,'model':'test-model',
            'choices':[{'index':0,'delta':{},'finish_reason':'stop'}]},
            {'id':'chat-fixture','object':'chat.completion.chunk','created':0,'model':'test-model',
            'choices':[],'usage':CHAT['usage']}]
        return httpx.Response(200,text=''.join('data: '+json.dumps(event)+'\n\n' for event in events)+'data: [DONE]\n\n',
            headers={'content-type':'text/event-stream'})
    with httpx.Client(transport=httpx.MockTransport(respond)) as client:
        model=ChatOpenAI(model='test-model',api_key='synthetic-not-a-real-key',http_client=client,
            streaming=streaming,stream_usage=True,max_retries=0)
        response=model.invoke([HumanMessage(content='synthetic text')])
    assert input_usage(response,provider)[0]==1100
    assert len(sent)==1


def test_real_responses_sdk_does_not_add_cached_tokens_twice():
    from langchain_openai import ChatOpenAI
    response={'id':'resp-fixture','object':'response','created_at':0,'model':'test-model','status':'completed',
        'output':[{'type':'message','role':'assistant','id':'msg-fixture','status':'completed',
            'content':[{'type':'output_text','text':'done','annotations':[]}]}],
        'usage':{'input_tokens':1100,'output_tokens':20,'total_tokens':1120,
            'input_tokens_details':{'cached_tokens':700},'output_tokens_details':{'reasoning_tokens':10}}}
    with httpx.Client(transport=httpx.MockTransport(lambda request:httpx.Response(200,json=response))) as client:
        model=ChatOpenAI(model='test-model',api_key='synthetic-not-a-real-key',http_client=client,
            use_responses_api=True,max_retries=0)
        message=model.invoke([HumanMessage(content='synthetic text')])
    assert input_usage(message,'openai')[0]==1100


def test_real_anthropic_sdk_cache_accounting_matches_standard_usage():
    from anthropic.types import Message,TextBlock,Usage
    from langchain_anthropic import ChatAnthropic
    model=ChatAnthropic(model='claude-test',api_key='synthetic-not-a-real-key',max_retries=0)
    response=Message(id='msg-fixture',type='message',role='assistant',model='claude-test',
        content=[TextBlock(type='text',text='done')],stop_reason='end_turn',stop_sequence=None,
        usage=Usage(input_tokens=100,output_tokens=20,cache_read_input_tokens=700,cache_creation_input_tokens=300))
    message=model._format_output(response).generations[0].message
    assert input_usage(message,'anthropic')[0]==1100


def test_real_google_sdk_thoughts_and_cache_are_not_extra_input():
    from google.genai import types
    from langchain_google_genai.chat_models import _response_to_result
    response=types.GenerateContentResponse(candidates=[types.Candidate(finish_reason='STOP',
        content=types.Content(role='model',parts=[types.Part(text='done')]))],
        usage_metadata=types.GenerateContentResponseUsageMetadata(prompt_token_count=1100,
            cached_content_token_count=700,candidates_token_count=20,thoughts_token_count=30,total_token_count=1150))
    message=_response_to_result(response).generations[0].message
    assert input_usage(message,'google_genai')[0]==1100


def test_factory_legacy_ollama_reports_prompt_count_without_normalized_usage(monkeypatch):
    from langchain_community.chat_models.ollama import ChatOllama
    def fake_stream(*args,**kwargs):
        yield json.dumps({'model':'llama3:latest','message':{'role':'assistant','content':'done'},
            'done':True,'prompt_eval_count':1100,'eval_count':20})
    monkeypatch.setattr(ChatOllama,'_create_chat_stream',fake_stream)
    model=ChatOllama(model='llama3')
    message=model.invoke([HumanMessage(content='synthetic text')])
    assert adapter_provider(model,'openai')=='ollama'  # Model tags need not carry a provider prefix.
    assert input_usage(message,'ollama')[0]==1100
