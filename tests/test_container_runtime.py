import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock,patch

import pytest
from utils import container_secrets
from utils.lazy_model import DeferredChatModel
from langchain_core.language_models.fake_chat_models import FakeListChatModel


@pytest.fixture(autouse=True)
def explicit_inputs(monkeypatch):
    monkeypatch.delenv('WORKERXY_CREDS_FILE',raising=False)
    monkeypatch.delenv('WORKERXY_CREDENTIALS_DIR',raising=False)


def test_directory_allowlist_and_no_home_fallback(tmp_path,monkeypatch):
    root=tmp_path/'secrets';root.mkdir()
    (root/'OPENAI_API_KEY').write_text('synthetic-test-key\n')
    (root/'not-a-credential').write_text('do not read')
    monkeypatch.setenv('WORKERXY_CREDENTIALS_DIR',str(root))
    assert container_secrets.load()=={'OPENAI_API_KEY':'synthetic-test-key'}
    from utils.credentials_helper import CredentialsHelper
    with patch.object(CredentialsHelper,'_load_from_creds_py',side_effect=AssertionError('legacy source must not run')), \
         patch.object(CredentialsHelper,'_load_from_vault',side_effect=AssertionError('vault prompt must not run')):
        helper=CredentialsHelper()
    assert helper.get_credential('OPENAI_KEY')=='synthetic-test-key'


@pytest.mark.parametrize('value',[[],{'UNKNOWN_CREDENTIAL':'PRIVATE_CANARY'},{'OPENAI_KEY':1}])
def test_json_rejects_unsupported_data_without_values(tmp_path,monkeypatch,value):
    target=tmp_path/'secret.json';target.write_text(json.dumps(value))
    monkeypatch.setenv('WORKERXY_CREDS_FILE',str(target))
    with pytest.raises(ValueError) as error:container_secrets.load()
    assert 'PRIVATE_CANARY' not in str(error.value)


def test_symlink_and_ambiguous_sources_rejected(tmp_path,monkeypatch):
    root=tmp_path/'secrets';root.mkdir();(root/'OPENAI_KEY').symlink_to(tmp_path/'outside')
    monkeypatch.setenv('WORKERXY_CREDENTIALS_DIR',str(root))
    with pytest.raises(ValueError):container_secrets.load()
    monkeypatch.setenv('WORKERXY_CREDS_FILE',str(tmp_path/'secret.json'))
    with pytest.raises(ValueError,match='one container'):container_secrets.load()


def test_legacy_exports_resolve_canonical_mounted_keys(tmp_path):
    root=tmp_path/'secrets';root.mkdir();(root/'OPENAI_API_KEY').write_text('synthetic-test-key')
    env={key:value for key,value in os.environ.items() if key in ('PATH','LANG','SSL_CERT_FILE')}
    env.update(HOME=str(tmp_path),WORKERXY_CREDENTIALS_DIR=str(root),PYTHONPATH=str(Path(__file__).resolve().parents[1]))
    result=subprocess.run([sys.executable,'-c','import creds; assert creds.OPENAI_KEY == "synthetic-test-key"; print("ok")'],env=env,capture_output=True,text=True,timeout=15)
    assert result.returncode==0,result.stderr
    assert result.stdout.strip()=='ok'


def test_deferred_factory_constructs_once_and_serializes_no_credentials():
    real=FakeListChatModel(responses=['fixture response'])
    factory=Mock(return_value=real)
    model=DeferredChatModel('fixture',factory)
    factory.assert_not_called()
    assert 'factory' not in model.model_dump()
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert all(value is real for value in pool.map(lambda _:model.resolve(),range(8)))
    factory.assert_called_once()
    assert model.invoke('hello').content=='fixture response'
    assert asyncio.run(model.ainvoke('hello')).content=='fixture response'


def test_factory_opt_in_preserves_default_constructor(monkeypatch):
    from utils.llm_provider import LLMFactory
    real=FakeListChatModel(responses=['fixture'])
    with patch.object(LLMFactory,'_create_llm',return_value=real) as construct:
        monkeypatch.delenv('WORKERXY_DEFER_MODEL_CLIENTS',raising=False)
        assert LLMFactory.get_llm('fixture') is real
        construct.assert_called_once()
        construct.reset_mock()
        monkeypatch.setenv('WORKERXY_DEFER_MODEL_CLIENTS','true')
        model=LLMFactory.get_llm('fixture')
        assert isinstance(model,DeferredChatModel)
        construct.assert_not_called()
        assert model.invoke('test').content=='fixture'
        construct.assert_called_once()


def test_gemini_image_helper_uses_shared_modern_sdk_without_legacy_dependency():
    import base64
    from types import SimpleNamespace
    from utils.ai_helper import AIHelper
    helper=AIHelper.__new__(AIHelper)
    helper.key='synthetic-test-key';helper.exact_model='fixture-gemini'
    client=SimpleNamespace(models=SimpleNamespace(generate_content=Mock(return_value=SimpleNamespace(text='fixture interpretation'))))
    with patch('google.genai.Client',return_value=client):
        assert helper.gemini_wrapper(base64.b64encode(b'fixture-bytes').decode(),'fixture context')=='fixture interpretation'
    args=client.models.generate_content.call_args.kwargs
    assert args['model']=='fixture-gemini'
    assert args['contents'][0]=='fixture context'
    assert args['contents'][1].inline_data.data==b'fixture-bytes'


def test_deferred_model_preserves_provider_token_counting_and_public_options():
    class ProviderFixture(FakeListChatModel):
        use_responses_api:bool=True
        def get_num_tokens(self,text):return 17
        def get_num_tokens_from_messages(self,messages,**kwargs):return 23
    real=ProviderFixture(responses=['fixture'])
    model=DeferredChatModel('fixture',lambda:real)
    assert model.get_num_tokens('test')==17
    assert model.get_num_tokens_from_messages([])==23
    assert model.use_responses_api is True
