"""Expose the configured numeric container UID to NSS clients such as OpenSSH.

Kernel identity/ownership never change. Records live only in the private tmpfs;
libnss-wrapper is preloaded by the image after OS package installation.
"""
import os
from pathlib import Path
import stat
import tempfile


IDENTITY_ROOT=Path('/tmp/workerxy-identity')


def identity_records(passwd, groups, uid, gid, home):
    if not Path(home).is_absolute() or any(char in home for char in ':\r\n\0'):
        raise ValueError('Invalid runtime home path')
    rows=[];found=False
    for row in passwd.splitlines():
        fields=row.split(':')
        if len(fields)>=7 and fields[2]==str(uid):
            fields[3]=str(gid);fields[5]=home;row=':'.join(fields);found=True
        rows.append(row)
    passwd='\n'.join(rows)+'\n';groups=groups.rstrip('\n')+'\n'
    if not found:
        passwd+=f'workerxy-{uid}:x:{uid}:{gid}:WorkerXY runtime:{home}:/bin/sh\n'
    if not any(len(row.split(':'))>=4 and row.split(':')[2]==str(gid) for row in groups.splitlines()):
        groups+=f'workerxy-{gid}:x:{gid}:\n'
    return passwd,groups


def prepare_runtime_identity():
    # Native/source launches retain the host NSS setup. Managed images supply
    # both references; a partially configured wrapper fails visibly.
    passwd_file=os.getenv('NSS_WRAPPER_PASSWD');group_file=os.getenv('NSS_WRAPPER_GROUP')
    if not passwd_file and not group_file:return
    if not passwd_file or not group_file:
        raise ValueError('Runtime identity references are incomplete')
    uid,gid=os.getuid(),os.getgid()
    paths=[Path(passwd_file),Path(group_file)]
    root=paths[0].parent
    if root != paths[1].parent or root != IDENTITY_ROOT or paths[0]==paths[1]:
        raise ValueError('Runtime identity files must use the private container tmpfs')
    try:root.mkdir(mode=0o700)
    except FileExistsError:pass
    info=root.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid!=uid or info.st_mode & 0o077:
        raise ValueError('Runtime identity directory is unsafe')
    values=identity_records(Path('/etc/passwd').read_text(),Path('/etc/group').read_text(),uid,gid,
                           os.environ.get('HOME','/data/home'))
    for path,value in zip(paths,values):
        staged=None
        try:
            with tempfile.NamedTemporaryFile(mode='w',dir=root,delete=False) as stream:
                staged=Path(stream.name)
                os.fchmod(stream.fileno(),0o600)
                stream.write(value);stream.flush();os.fsync(stream.fileno())
            os.replace(staged,path)
        finally:
            if staged is not None:staged.unlink(missing_ok=True)
