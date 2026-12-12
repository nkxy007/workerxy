"""Standalone Compose, persistent initialization and actual SDK entrypoint contracts."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess

import pytest
import yaml

ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('standalone_interface_runtime',ROOT/'docker/interfaces/runtime.py')
runtime=importlib.util.module_from_spec(spec);spec.loader.exec_module(runtime)


def test_separate_compose_profiles_exclude_noc_models_and_duplicate_voice():
    compose=yaml.safe_load((ROOT/'compose.interfaces.yaml').read_text())
    services=compose['services']
    assert set(services)=={'initialize','credentials','broker','mcp','cli','tui','streamlit','headless'}
    for name in ('cli','tui','streamlit','headless'):
        service=services[name]
        assert service['image']=='${INTERFACE_IMAGE:?Configure an immutable interface image}'
        assert service['profiles']==[name] and service['command']==[name]
        assert service['read_only'] and service['cap_drop']==['ALL']
        assert service['pull_policy']=='never' and not service.get('build')
        assert not any('docker.sock' in volume.get('source','') for volume in service['volumes'])
        assert all('admin-password' not in volume.get('source','') for volume in service['volumes'])
    assert services['cli']['tty'] and services['tui']['stdin_open']
    assert services['streamlit']['ports'] == [
        '${STREAMLIT_PORT:-8501}:8501',
        '127.0.0.1:${VOICE_PORT:-8765}:8765',
    ]
    assert not services['broker'].get('ports') and not services['mcp'].get('ports')
    assert services['broker']['hostname']=='broker'
    assert services['broker']['environment']['RABBITMQ_NODENAME']=='rabbit@broker'
    assert set(services['mcp']['depends_on'])=={'initialize'}


def test_existing_cli_and_agent_backed_tui_commands_are_preserved():
    assert runtime.interface_command('cli',['--model','chosen'])==['workerxy','cli','--multi-user','--model','chosen']
    assert runtime.interface_command('tui',[])==['workerxy','cli','--multi-user','--tui-enhanced']
    assert runtime.interface_command('headless',['--model','chosen'])==['workerxy','headless','--model','chosen']
    with pytest.raises(ValueError):runtime.interface_command('cli',['--tui-enhanced'])
    with pytest.raises(ValueError):runtime.interface_command('streamlit',['--server.port=9999'])
    command=runtime.interface_command('streamlit',[])
    assert Path(command[4]).is_file() and '--server.address=0.0.0.0' in command


def test_fresh_initialization_is_password_protected_and_never_reseeds(tmp_path,monkeypatch):
    root=tmp_path/'data';root.mkdir(mode=0o700)
    for name in ('home','providers','control','broker'):(root/name).mkdir(mode=0o700)
    monkeypatch.setenv('HOME',str(root/'home'))
    monkeypatch.setenv('WORKERXY_CREDENTIALS_DIR',str(root/'providers'))
    monkeypatch.setenv('WORKERXY_SECRET_KEY','isolated-initializer-test')
    prior=os.umask(0o077)
    try:first=runtime.initialize(root)
    finally:os.umask(prior)
    before={p.relative_to(root):p.read_bytes() for p in root.rglob('*') if p.is_file() and p.name!='.initialize.lock'}
    second=runtime.initialize(root)
    assert first==second
    assert all((root/path).read_bytes()==value for path,value in before.items())
    from rbac.repository import SQLiteRBACRepository
    repository=SQLiteRBACRepository(config_dir=root/'home/.net-deepagent/rbac')
    users=repository.list_users()
    assert len(users)==1 and users[0].username=='admin' and users[0].password_hash
    assert len((root/'admin-password').read_text())>=20
    assert str(root/'admin-password') not in json.dumps(first)
    definitions=json.loads((root/'broker/definitions.json').read_text())
    assert [user['name'] for user in definitions['users']]==['workerxy']
    assert definitions['vhosts']==[{'name':'workerxy'}]
    assert (root/'broker/rabbitmq.conf').stat().st_mode&0o777==0o444
    assert (root/'broker/definitions.json').stat().st_mode&0o777==0o444
    assert (root/'admin-password').stat().st_mode&0o777==0o600
    (root/'control/voice.key').write_text('changed')
    with pytest.raises(ValueError,match='key changed'):runtime.initialize(root)


def test_unmarked_or_linked_state_is_refused_without_importing_history(tmp_path):
    root=tmp_path/'data';root.mkdir(mode=0o700)
    for name in ('home','providers','control','broker'):(root/name).mkdir(mode=0o700)
    (root/'home/development-history').write_text('Do not import')
    with pytest.raises(ValueError,match='unmarked'):runtime.initialize(root)
    linked=tmp_path/'linked';linked.symlink_to(root,target_is_directory=True)
    with pytest.raises(ValueError):runtime.initialize(linked)
    secret=tmp_path/'key';secret.write_text('test');alias=tmp_path/'alias';alias.symlink_to(secret)
    with pytest.raises(OSError):runtime.read_private(alias)


@pytest.mark.skipif(os.getuid()==0,reason='Launcher requires non-root owner')
def test_docker_only_configuration_requires_digest_and_forwards_cli_arguments(tmp_path):
    data=tmp_path/'owned';log=tmp_path/'docker-arguments';tools=tmp_path/'tools';tools.mkdir()
    docker=tools/'docker';docker.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$TEST_DOCKER_LOG"\n');docker.chmod(0o700)
    env=dict(os.environ,WORKERXY_INTERFACES_DATA_ROOT=str(data),PATH=str(tools)+os.pathsep+os.environ['PATH'],TEST_DOCKER_LOG=str(log))
    script=['sh',str(ROOT/'scripts/workerxy-interfaces')]
    bad=subprocess.run([*script,'configure','--image','workerxy:latest'],env=env,capture_output=True)
    assert bad.returncode and not data.exists()
    configured=subprocess.run([*script,'configure','--image','sha256:'+'a'*64],env=env,capture_output=True)
    assert configured.returncode==0,configured.stderr
    before=(data/'compose.env').read_bytes()
    assert b'INTERFACE_IMAGE=sha256:' in before and b'CLI_IMAGE=' not in before
    for mode in ('--cli','--tui','--headless'):
        assert subprocess.run([*script,mode,'--model','chosen'],env=env,capture_output=True).returncode==0
        assert log.read_text().splitlines()[-3:]==[mode[2:],'--model','chosen']
    assert subprocess.run([*script,'cli','--model','chosen'],env=env,capture_output=True).returncode==0
    assert log.read_text().splitlines()[-3:]==['cli','--model','chosen']
    assert subprocess.run([*script,'configure','--image','sha256:'+'b'*64],env=env,capture_output=True).returncode
    assert (data/'compose.env').read_bytes()==before


def test_single_image_builder_has_all_extras_and_no_mode_specific_healthcheck():
    dockerfile=(ROOT/'docker/interfaces/Dockerfile').read_text()
    assert 'AS interfaces' in dockerfile and 'AS tui' not in dockerfile and 'AS streamlit' not in dockerfile
    assert '-r /build/tui.txt -r /build/streamlit.txt' in dockerfile
    assert 'HEALTHCHECK NONE' in dockerfile
    builder=(ROOT/'scripts/build-interface-images.py').read_text()
    assert "roles=['interfaces']" in builder and '--with-tui' not in builder and '--with-streamlit' not in builder


@pytest.mark.parametrize('kind', ['cli', 'tui', 'headless'])
def test_existing_hashicorp_flag_selects_remote_source_before_loading(kind, monkeypatch):
    from utils import credentials_helper
    calls = []
    monkeypatch.setenv('WORKERXY_CREDENTIALS_BACKEND', 'files')
    monkeypatch.setattr(credentials_helper, 'CredentialsHelper',
        lambda **kw: calls.append((os.environ['WORKERXY_CREDENTIALS_BACKEND'], kw)))
    runtime.load_runtime_credentials(kind, ['--hashicorp'])
    assert calls == [('hashicorp', {'use_vault': False})]


def test_hashicorp_flag_cannot_silently_override_another_vault_source(monkeypatch):
    monkeypatch.setenv('WORKERXY_CREDENTIALS_BACKEND', 'local-vault')
    with pytest.raises(ValueError, match='conflicts'):
        runtime.load_runtime_credentials('cli', ['--hashicorp'])


def test_credential_setup_is_one_shot_and_does_not_start_dependencies():
    compose = yaml.safe_load((ROOT/'compose.interfaces.yaml').read_text())
    service = compose['services']['credentials']
    assert service['command'] == ['credentials'] and service['profiles'] == ['setup']
    assert service['read_only'] and service['cap_drop'] == ['ALL']
    assert not service.get('depends_on') and not service.get('ports')
    assert service['stdin_open'] and service['tty']
    assert service['volumes'][0]['target'] == '/installation'
    assert not service['volumes'][0].get('read_only')


@pytest.mark.skipif(os.getuid()==0, reason='Launcher requires non-root owner')
def test_credentials_launcher_does_not_start_mcp_or_broker(tmp_path):
    data=tmp_path/'owned';tools=tmp_path/'tools';tools.mkdir();log=tmp_path/'args'
    docker=tools/'docker';docker.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$TEST_DOCKER_LOG"\n');docker.chmod(0o700)
    env=dict(os.environ,WORKERXY_INTERFACES_DATA_ROOT=str(data),PATH=str(tools)+os.pathsep+os.environ['PATH'],TEST_DOCKER_LOG=str(log))
    launcher=['sh',str(ROOT/'scripts/workerxy-interfaces')]
    assert subprocess.run([*launcher,'configure','--image','sha256:'+'a'*64],env=env,capture_output=True).returncode==0
    assert subprocess.run([*launcher,'credentials','--template'],env=env,capture_output=True).returncode==0
    args=log.read_text().splitlines()
    assert '--no-deps' in args
    assert args[args.index('-T')+1:]==['credentials','credentials','--template']
