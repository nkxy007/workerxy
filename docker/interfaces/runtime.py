"""Thin container lifecycle around the installed WorkerXY entrypoints."""
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import secrets
import stat
import sys
import tempfile
import uuid


def read_private(path):
    path=Path(path)
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,'rb') as stream:
        info=os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.getuid() or info.st_mode&0o022:
            raise ValueError('Interface secret must be an owned regular file without write access for others')
        value=stream.read(65537).strip()
    if not 1<=len(value)<=65536: raise ValueError('Missing or oversized interface secret')
    return value.decode()


def write(path,value,mode=0o600):
    path=Path(path)
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,mode)
    os.fchmod(fd,mode)
    with os.fdopen(fd,'w') as stream:
        stream.write(value);stream.flush();os.fsync(stream.fileno())


def initialize(root):
    root=Path(root)
    if root.is_symlink() or root.stat().st_uid!=os.getuid() or root.stat().st_mode&0o077:
        raise ValueError('Initialization requires an owned private data root')
    home=root/'home';marker=home/'.net-deepagent/interface-installation.json'
    fd=os.open(root/'.initialize.lock',os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW,0o600)
    with os.fdopen(fd,'w') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        if marker.exists():
            identity=json.loads(read_private(marker))
            if identity['uid']!=os.getuid() or identity['gid']!=os.getgid():raise ValueError('Installation ownership differs')
            for name,digest in identity['keys'].items():
                if hashlib.sha256(read_private(root/'control'/name).encode()).hexdigest()!=digest:
                    raise ValueError('Persistent interface key changed')
            if not (home/'.net-deepagent/rbac/rbac.db').is_file():raise ValueError('Initialized RBAC data is missing')
            return identity
        if any(home.iterdir()) or any((root/'control').iterdir()) or any((root/'broker').iterdir()):
            raise ValueError('Refusing to adopt unmarked or partially initialized data')
        voice=secrets.token_urlsafe(48);password=secrets.token_urlsafe(24);broker=secrets.token_urlsafe(36)
        write(root/'control/voice.key',voice)
        write(root/'control/broker.url','amqp://workerxy:'+broker+'@broker:5672/workerxy')
        write(root/'admin-password',password)
        os.environ['WORKERXY_SECRET_KEY']=voice
        os.environ['WORKERXY_CREDENTIALS_DIR']=str(root/'providers')
        from rbac.repository import DEFAULT_ROLES_DATA,SQLiteRBACRepository
        from rbac.schemas import RoleConfigModel,UserConfigModel
        from rbac.resolver import hash_password
        config=home/'.net-deepagent'
        config.mkdir(mode=0o700)
        repo=SQLiteRBACRepository(config_dir=config/'rbac')
        for role in DEFAULT_ROLES_DATA['roles']:repo.save_role(RoleConfigModel(**role))
        repo.save_user(UserConfigModel(username='admin',display_name='Interface administrator',roles=['admin'],active=True,password_hash=hash_password(password)))
        repo.set_meta('schema_version','1');repo.set_meta('default_role','viewer')
        write(config/'rbac/sso.json',json.dumps({'enabled':False}))
        (config/'mcp').mkdir(mode=0o700)
        write(config/'mcp/servers.json',json.dumps({'servers':[{'name':'network_tools_server','url':'http://mcp:8000/mcp','transport':'streamable_http','enabled':True,'critical':True,'prefix':True}]}))
        salt=secrets.token_bytes(4)
        import base64
        hashed=base64.b64encode(salt+hashlib.sha256(salt+broker.encode()).digest()).decode()
        definitions={'users':[{'name':'workerxy','password_hash':hashed,'hashing_algorithm':'rabbit_password_hashing_sha256','tags':[]}],
            'vhosts':[{'name':'workerxy'}],'permissions':[{'user':'workerxy','vhost':'workerxy','configure':'.*','write':'.*','read':'.*'}]}
        (root/'broker').chmod(0o755)
        write(root/'broker/definitions.json',json.dumps(definitions),0o444)
        write(root/'broker/rabbitmq.conf','listeners.tcp.default = 5672\ndefinitions.import_backend = local_filesystem\ndefinitions.local.path = /etc/rabbitmq/workerxy/definitions.json\nvm_memory_high_watermark.absolute = 256MiB\ndisk_free_limit.absolute = 256MiB\nlog.console = true\nlog.console.level = warning\n',0o444)
        identity={'schema_version':1,'id':str(uuid.uuid4()),'uid':os.getuid(),'gid':os.getgid(),
            'keys':{name:hashlib.sha256(read_private(root/'control'/name).encode()).hexdigest() for name in ('voice.key','broker.url')}}
        write(marker,json.dumps(identity))
        return identity


def interface_command(kind,extra):
    if kind in {'cli','tui'}:
        if '--tui-enhanced' in extra and kind=='cli':raise ValueError('Select --tui for enhanced TUI mode')
        return ['workerxy','cli','--multi-user',*(['--tui-enhanced'] if kind=='tui' else []),*extra]
    if kind=='headless':
        return ['workerxy','headless',*extra]
    if kind=='streamlit':
        if extra:raise ValueError('Streamlit server options are fixed by the container contract')
        module=importlib.util.find_spec('ui')
        path=Path(next(iter(module.submodule_search_locations)))/'app.py'
        return [sys.executable,'-m','streamlit','run',str(path),'--server.address=0.0.0.0','--server.port=8501',
                '--server.headless=true','--browser.gatherUsageStats=false','--server.fileWatcherType=none']
    raise ValueError('Unknown interface')


def load_runtime_credentials(kind, extra):
    # Retain the existing CLI/headless --hashicorp option. Resolve it before any
    # agent imports; a pre-existing file source must not silently swallow it.
    if kind in {'cli', 'tui', 'headless'} and '--hashicorp' in extra:
        backend = os.getenv('WORKERXY_CREDENTIALS_BACKEND') or 'files'
        if backend not in {'files', 'hashicorp'}:
            raise ValueError('--hashicorp conflicts with the selected credential source')
        os.environ['WORKERXY_CREDENTIALS_BACKEND'] = 'hashicorp'
    from utils.credentials_helper import CredentialsHelper
    try:
        CredentialsHelper(use_vault=False)
    except ValueError:
        raise ValueError('Configured credentials unavailable; check source, Vault access and permissions') from None


def main():
    from utils.runtime_identity import prepare_runtime_identity
    prepare_runtime_identity()
    os.umask(0o077)
    kind=sys.argv[1] if len(sys.argv)>1 else 'cli';extra=sys.argv[2:]
    if kind in {'--cli','--tui','--streamlit','--headless'}:kind=kind[2:]
    if kind in {'--help','-h'}:
        print('WorkerXY interface modes: --cli, --tui, --streamlit, --headless (also positional); setup: credentials; internal: initialize, mcp');return
    if kind=='credentials':
        from net_deepagent_cli.credential_setup import main as setup_credentials
        setup_credentials('/installation', extra)
        return
    if kind=='initialize':
        print(json.dumps({'initialized':True,'id':initialize('/installation')['id']}));return
    from utils.mcp_runtime import check_commands
    check_commands()
    home=Path(os.environ['HOME'])
    marker=home/'.net-deepagent/interface-installation.json'
    identity=json.loads(read_private(marker))
    if identity['uid']!=os.getuid() or identity['gid']!=os.getgid():raise ValueError('Installation owner mismatch')
    for filename,key in [('voice.key','WORKERXY_SECRET_KEY'),('broker.url','RABBITMQ_URL')]:
        value=read_private('/run/workerxy-control/'+filename)
        if hashlib.sha256(value.encode()).hexdigest()!=identity['keys'][filename]:raise ValueError('Persistent key differs')
        os.environ[key]=value
        if key == 'WORKERXY_SECRET_KEY':
            os.environ[key+'_FILE']='/run/workerxy-control/'+filename
    os.environ['WORKERXY_MULTI_USER']='1'
    load_runtime_credentials(kind, extra)
    if kind=='mcp':
        import uvicorn,mcp_servers
        from mcp.server.transport_security import TransportSecuritySettings
        server=mcp_servers.mcp
        server.settings.transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=True,
            allowed_hosts=['mcp:*','localhost:*','127.0.0.1:*'],allowed_origins=['http://localhost:*','http://127.0.0.1:*'])
        uvicorn.run(server.streamable_http_app(),host='0.0.0.0',port=8000,timeout_graceful_shutdown=10,access_log=False)
        return
    command=interface_command(kind,extra)
    if '--help' not in extra:
        fd=os.open(home/'.active-interface.lock',os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW,0o600)
        try:fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:raise ValueError('Another interface owns this data root; stop it or use a separate installation') from None
        os.set_inheritable(fd,True)
    os.execvp(command[0],command)


if __name__=='__main__':
    try:main()
    except (ValueError,OSError,KeyError) as exc:raise SystemExit('Interface startup refused: '+str(exc)) from None
