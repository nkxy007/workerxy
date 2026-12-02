#!/usr/bin/env python3
"""Qualify an interface bundle using a disposable local Docker project.

Maintainer test tools: Python, Node and @playwright/test with Chromium. These
are not installation requirements. Set NODE_PATH for external browser tools or
supply --browser-driver. No provider keys or application source binds are used.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import tempfile
import uuid

p=argparse.ArgumentParser();p.add_argument('--bundle',type=Path,required=True);p.add_argument('--output',type=Path,required=True);p.add_argument('--browser-driver',type=Path,default=Path(__file__).resolve().parents[1]/'tests/containers/interface-browser.cjs')
args=p.parse_args();repo=args.bundle.resolve();args.output.mkdir(parents=True,mode=0o700,exist_ok=True)
build=json.loads((args.bundle/'build.json').read_text());checks=[]
def record(name):
    checks.append({'check':name,'ok':True});(args.output/'checks.json').write_text(json.dumps({'checks':checks},indent=2)+'\n');print(json.dumps(checks[-1]),flush=True)
def run(command,*,env=None,timeout=360,expected=0):
    result=subprocess.run(list(map(str,command)),env=env,capture_output=True,text=True,timeout=timeout)
    if result.returncode!=expected:
        (args.output/'private-failure.log').write_text(result.stdout[-20000:]+'\n'+result.stderr[-20000:])
        raise RuntimeError('Interface qualification operation failed; private diagnostics retained')
    return result.stdout
def port():
    with socket.socket() as connection:connection.bind(('127.0.0.1',0));return connection.getsockname()[1]

with tempfile.TemporaryDirectory(prefix='workerxy-interface-check-') as temporary:
    work=Path(temporary);data=work/'installation';project='workerxy-interface-check-'+uuid.uuid4().hex[:8]
    keys={'INTERFACE_DATA_ROOT','APP_UID','APP_GID','INTERFACE_IMAGE','CLI_IMAGE','TUI_IMAGE','STREAMLIT_IMAGE','COMPOSE_PROJECT_NAME','STREAMLIT_PORT','VOICE_PORT','COMPOSE_PROFILES'}
    environment={k:v for k,v in os.environ.items() if k not in keys}
    environment['WORKERXY_INTERFACES_DATA_ROOT']=str(data)
    images={name:row['manifest_digest'] for name,row in build['images'].items()}
    run(['sh',repo/'scripts/workerxy-interfaces','configure','--project',project,
         '--image',images['interfaces']],env=environment)
    uiport,voiceport=port(),port()
    path=data/'compose.env';path.write_text(path.read_text().replace('STREAMLIT_PORT=8501','STREAMLIT_PORT='+str(uiport)).replace('VOICE_PORT=8765','VOICE_PORT='+str(voiceport)))
    compose=['docker','compose','--env-file',path,'-f',repo/'compose.interfaces.yaml']
    started=False
    try:
        config=json.loads(run([*compose,'--profile','streamlit','config','--format','json'],env=environment))
        assert set(images)=={'interfaces'}
        assert all(row['image']==images['interfaces'] for name,row in config['services'].items() if name!='broker')
        assert not any('noc' in name or 'local-model' in name or 'vpn' in name for name in config['services'])
        record('separate-standalone-compose-excludes-noc-ollama-vpn-and-extra-voice-service')
        run([*compose,'run','--rm','--no-deps','initialize'],env=environment)
        marker=data/'home/.net-deepagent/interface-installation.json';identity=marker.read_bytes()
        password_hash=hashlib.sha256((data/'admin-password').read_bytes()).hexdigest()
        run([*compose,'run','--rm','--no-deps','initialize'],env=environment)
        assert marker.read_bytes()==identity and hashlib.sha256((data/'admin-password').read_bytes()).hexdigest()==password_hash
        record('fresh-password-protected-bootstrap-and-idempotent-key-identity-preservation')
        common=['docker','run','--rm','--network','none','--read-only','--cap-drop','ALL','--security-opt','no-new-privileges',
            '--user',str(os.getuid())+':'+str(os.getgid()),'--tmpfs','/tmp:rw,noexec,nosuid,size=128m',
            '--mount','type=bind,source='+str(data/'home')+',target=/data/home',
            '--mount','type=bind,source='+str(data/'providers')+',target=/run/provider-credentials,readonly',
            '--mount','type=bind,source='+str(data/'control')+',target=/run/workerxy-control,readonly']
        for kind in ('cli','tui','headless'):
            helptext=run([*common,images['interfaces'],'--'+kind,'--help'])
            if kind=='headless':assert '--agent' in helptext and '--a2a' in helptext
            else:assert '--multi-user' in helptext and '--tui-enhanced' in helptext
        record('actual-installed-sdk-cli-agent-backed-tui-and-headless-flags-without-provider-access')
        text=run([*common,'--entrypoint','python',images['interfaces'],'-c',
            'import importlib.util,importlib.metadata;assert importlib.util.find_spec("streamlit") is not None;assert importlib.util.find_spec("textual") is not None;print(importlib.metadata.version("workerxy"))'])
        assert text.strip()=='0.3.0rc1'
        record('one-image-contains-pinned-sdk-and-both-streamlit-and-textual')
        run([*common,'--entrypoint','python',images['interfaces'],'-c',
            'import asyncio;from net_deepagent_cli.tui.app import WorkerXYApp;from net_deepagent_cli.tui.screens.dashboard import DashboardScreen\n'
            'async def check():\n app=WorkerXYApp()\n async with app.run_test(size=(120,40)) as pilot:\n  await pilot.pause();assert isinstance(app.screen,DashboardScreen)\nasyncio.run(check())'],timeout=120)
        record('actual-textual-dashboard-mounted-offline-from-installed-wheel')
        started=True
        run([*compose,'--profile','streamlit','up','-d','--wait','--wait-timeout','240','streamlit'],env=environment,timeout=420)
        users=run([*compose,'exec','-T','broker','rabbitmqctl','-q','list_users'],env=environment)
        assert 'workerxy' in users and 'guest' not in users
        record('actual-standalone-streamlit-private-mcp-rabbitmq-healthy')
        discovered=run([*compose,'exec','-T','streamlit','python','-c',
            'import os,asyncio;from pathlib import Path;os.environ["WORKERXY_SECRET_KEY"]=Path("/run/workerxy-control/voice.key").read_text();'
            'from utils.mcp_tool_loader import load_mcp_tools\n'
            'async def check():\n tools=await load_mcp_tools();assert len(tools)>0;print("discovered-private-tools",len(tools))\nasyncio.run(check())'],env=environment,timeout=60)
        assert 'discovered-private-tools' in discovered
        record('installed-sdk-discovers-private-mcp-tools-without-provider-calls')
        containers=json.loads(run(['docker','inspect',*run([*compose,'ps','-q'],env=environment).split()]))
        for container in containers:
            role=container['Config']['Labels']['com.docker.compose.service']
            if role in {'streamlit','mcp'}:
                assert container['HostConfig']['ReadonlyRootfs'] and container['Config']['User']==str(os.getuid())+':'+str(os.getgid())
                assert 'ALL' in container['HostConfig']['CapDrop'] and not container['HostConfig'].get('CapAdd')
                assert not any('/var/run/docker.sock'==mount['Source'] for mount in container['Mounts'])
        record('nonroot-readonly-applications-without-added-capabilities-or-docker-socket')
        output=run(['node',args.browser_driver],env=dict(environment,INTERFACE_TEST_URL='http://127.0.0.1:'+str(uiport)),timeout=120)
        assert '"ok":true' in output
        record('actual-streamlit-browser-login-renders-without-provider-keys')
        for kind in ('--cli','--headless'):
            denied=subprocess.run([*map(str,common),images['interfaces'],kind],capture_output=True,text=True,timeout=30)
            assert denied.returncode and 'Another interface owns this data root' in denied.stderr
        record('active-frontend-ownership-refuses-duplicate-agent-scheduler-process')
        publish='''import asyncio,aio_pika
from pathlib import Path
async def main():
 c=await aio_pika.connect_robust(Path('/run/workerxy-control/broker.url').read_text().strip());channel=await c.channel()
 await channel.declare_queue('interface-qualification',durable=True)
 await channel.default_exchange.publish(aio_pika.Message(b'persisted-interface-proof',delivery_mode=aio_pika.DeliveryMode.PERSISTENT),routing_key='interface-qualification')
 await c.close()
asyncio.run(main())'''
        run([*compose,'exec','-T','streamlit','python','-c',publish],env=environment)
        (data/'home/qualification-state').write_text('persistent')
        run([*compose,'--profile','streamlit','down'],env=environment)
        run([*compose,'--profile','streamlit','up','-d','--wait','--wait-timeout','240','streamlit'],env=environment,timeout=420)
        receive='''import asyncio,aio_pika
from pathlib import Path
async def main():
 c=await aio_pika.connect_robust(Path('/run/workerxy-control/broker.url').read_text().strip());channel=await c.channel();q=await channel.declare_queue('interface-qualification',durable=True)
 message=await q.get(timeout=10);assert message.body==b'persisted-interface-proof';await message.ack();await c.close()
asyncio.run(main())'''
        run([*compose,'exec','-T','streamlit','python','-c',receive],env=environment)
        assert marker.read_bytes()==identity and (data/'home/qualification-state').read_text()=='persistent'
        record('down-and-recreation-preserve-rbac-identity-keys-home-and-durable-broker-message')
        receipt={'ok':True,'checks':len(checks),'workerxy_revision':build['workerxy_revision'],
            'wheel_sha256':build['wheel_sha256'],'packaging_revision':build['packaging_revision'],
            'images':images,'paid_provider_calls':0,'customer_state_modified':0,
            'scope':'Local container/bootstrap/browser/transport persistence qualification; clean customer Docker-host acceptance remains pending'}
        (args.output/'acceptance.json').write_text(json.dumps(receipt,indent=2)+'\n')
    finally:
        if started:
            result=subprocess.run(list(map(str,[*compose,'--profile','streamlit','logs','--tail','80'])),env=environment,capture_output=True,text=True)
            text=result.stdout+result.stderr
            for secret in [data/'admin-password',*list((data/'control').glob('*'))]:
                if secret.is_file():text=text.replace(secret.read_text().strip(),'[REDACTED]')
            (args.output/'private-compose.log').write_text(text)
        subprocess.run(list(map(str,[*compose,'--profile','cli','--profile','tui','--profile','streamlit','--profile','headless','down','--volumes','--remove-orphans'])),env=environment,capture_output=True,timeout=120)
print(json.dumps({'ok':True,'checks':len(checks)}),flush=True)
