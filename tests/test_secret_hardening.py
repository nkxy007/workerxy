import ast
from pathlib import Path
import pytest
from utils import container_secrets


def test_container_secret_refuses_world_writable_files(tmp_path,monkeypatch):
    secret=tmp_path/'provider.json';secret.write_text('{"OPENAI_KEY":"synthetic-canary"}');secret.chmod(0o666)
    monkeypatch.setenv('WORKERXY_CREDS_FILE',str(secret));monkeypatch.delenv('WORKERXY_CREDENTIALS_DIR',raising=False)
    with pytest.raises(ValueError) as caught:container_secrets.load()
    assert 'synthetic-canary' not in str(caught.value)


def test_composite_optional_integrations_use_shared_helper():
    tree=ast.parse((Path(__file__).parents[1]/'net_deepagent_cli/entrypoint.py').read_text())
    assert not any(isinstance(n,ast.Import) and any(a.name=='creds' for a in n.names) for n in ast.walk(tree))
    assert sum(isinstance(n,ast.Call) and isinstance(n.func,ast.Attribute) and n.func.attr=='get_credential' for n in ast.walk(tree))>=4


def test_explicit_container_source_remains_exclusive_on_later_singleton_calls(tmp_path,monkeypatch):
    from unittest.mock import Mock
    from utils import credentials_helper
    secret=tmp_path/'credentials.json';secret.write_text('{"OPENAI_KEY":"synthetic-fixture"}')
    monkeypatch.setenv('WORKERXY_CREDS_FILE',str(secret));monkeypatch.delenv('WORKERXY_CREDENTIALS_DIR',raising=False)
    monkeypatch.setattr(credentials_helper,'_instance',None)
    monkeypatch.setenv('OPENAI_KEY','ambient-fixture')
    monkeypatch.setenv('OPENAI_API_KEY','ambient-fixture')
    helper=credentials_helper.get_helper(use_vault=False)
    load=Mock();monkeypatch.setattr(helper,'_load_from_hashicorp',load)
    assert credentials_helper.get_helper(use_hashicorp=True) is helper
    load.assert_not_called()


def test_mounted_canonical_alias_wins_over_ambient_legacy_alias(tmp_path,monkeypatch):
    from utils.credentials_helper import CredentialsHelper
    secret=tmp_path/'credentials.json';secret.write_text('{"OPENAI_API_KEY":"mounted-fixture"}')
    monkeypatch.setenv('WORKERXY_CREDS_FILE',str(secret));monkeypatch.delenv('WORKERXY_CREDENTIALS_DIR',raising=False)
    monkeypatch.setenv('OPENAI_KEY','ambient-fixture');monkeypatch.setenv('OPENAI_API_KEY','ambient-fixture')
    helper=CredentialsHelper(use_vault=False)
    assert helper.get_credential('OPENAI_KEY')=='mounted-fixture'


@pytest.mark.parametrize('names',[
    ('OPENAI_KEY','OPENAI_API_KEY'),('ANTHROPIC_KEY','ANTHROPIC_API_KEY'),
    ('GEMINI_KEY','GOOGLE_API_KEY','GEMINI_API_KEY'),('DEEPSEEK_KEY','DEEPSEEK_API_KEY'),
    ('XAI_KEY','XAI_API_KEY','GROK_KEY'),('GROQ_KEY','GROQ_API_KEY'),
    ('CEREBRAS_KEY','CEREBRAS_API_KEY'),('TAVILY_SEARCH_KEY','TAVILY_API_KEY')])
def test_all_mounted_provider_aliases_are_consistent(tmp_path,monkeypatch,names):
    import json
    from utils.credentials_helper import CredentialsHelper
    target=tmp_path/'credentials.json';target.write_text(json.dumps({names[-1]:'mounted-fixture'}))
    monkeypatch.setenv('WORKERXY_CREDS_FILE',str(target));monkeypatch.delenv('WORKERXY_CREDENTIALS_DIR',raising=False)
    for name in names:monkeypatch.setenv(name,'ambient-fixture')
    helper=CredentialsHelper(use_vault=False)
    assert all(helper.get_credential(name)=='mounted-fixture' for name in names)


def test_conflicting_mounted_aliases_fail_without_values(tmp_path,monkeypatch):
    from utils.credentials_helper import CredentialsHelper
    target=tmp_path/'credentials.json';target.write_text('{"OPENAI_KEY":"CANARY_ONE","OPENAI_API_KEY":"CANARY_TWO"}')
    monkeypatch.setenv('WORKERXY_CREDS_FILE',str(target));monkeypatch.delenv('WORKERXY_CREDENTIALS_DIR',raising=False)
    with pytest.raises(ValueError) as caught:CredentialsHelper(use_vault=False)
    assert 'CANARY' not in str(caught.value)


def test_provider_source_cannot_override_file_backed_deployment_signing_key(tmp_path,monkeypatch):
    from utils.credentials_helper import CredentialsHelper
    target=tmp_path/'credentials.json';target.write_text('{"WORKERXY_SECRET_KEY":"UNTRUSTED_PROVIDER_VALUE"}')
    monkeypatch.setenv('WORKERXY_CREDS_FILE',str(target));monkeypatch.delenv('WORKERXY_CREDENTIALS_DIR',raising=False)
    monkeypatch.setenv('WORKERXY_SECRET_KEY_FILE','/run/secrets/WORKERXY_SECRET_KEY')
    monkeypatch.setenv('WORKERXY_SECRET_KEY','DEPLOYMENT_VALUE')
    with pytest.raises(ValueError) as caught:CredentialsHelper(use_vault=False)
    assert 'VALUE' not in str(caught.value)
