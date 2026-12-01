#!/usr/bin/env python3
"""Build pinned standalone interfaces without copying a working checkout."""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tarfile
import tempfile

ROOT=Path(__file__).resolve().parents[1]


def sha(path):
    with Path(path).open('rb') as stream:return hashlib.file_digest(stream,'sha256').hexdigest()


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--wheel',type=Path,help='Reuse an already prepared wheel; its pinned checksum is still verified')
    parser.add_argument('--with-tui',action='store_true')
    parser.add_argument('--with-streamlit',action='store_true')
    args=parser.parse_args()
    output=args.output.expanduser().absolute()
    if output.exists() or ROOT in output.parents or any(p.is_symlink() for p in (output,*output.parents)):
        parser.error('Choose a new output directory outside the source repository')
    inputs=[*sorted((ROOT/'docker/interfaces').glob('*')),ROOT/'compose.interfaces.yaml',
            ROOT/'scripts/workerxy-interfaces',ROOT/'docs/deployment/INTERFACES.md',Path(__file__).resolve()]
    names=[str(p.relative_to(ROOT)) for p in inputs if p.is_file()]
    tracked=set(subprocess.check_output(['git','ls-files','-z','--',*names],cwd=ROOT,text=True).split('\0'))
    if set(names)-tracked or subprocess.run(['git','diff','--quiet','HEAD','--',*names],cwd=ROOT).returncode:
        parser.error('Commit the interface build inputs first; unrelated working files are never exported')
    source=json.loads((ROOT/'docker/interfaces/source.json').read_text())
    fingerprints={name:sha(ROOT/name) for name in names}
    revision=subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip()
    report={'schema_version':1,'workerxy_revision':source['workerxy_revision'],
            'wheel_sha256':source['wheel_sha256'],'packaging_revision':revision,
            'packaging_inputs':fingerprints,'images':{}}
    output.mkdir(parents=True)
    with tempfile.TemporaryDirectory(prefix='workerxy-interface-build-') as temporary:
        context=Path(temporary)/'context';context.mkdir()
        for path in (ROOT/'docker/interfaces').iterdir():
            if path.is_symlink():raise ValueError('Build inputs must not be links')
            if path.is_file() and path.suffix!='.in':shutil.copyfile(path,context/path.name)
        (context/'wheels').mkdir()
        if args.wheel:
            wheel=args.wheel.resolve()
        else:
            checkout=Path(temporary)/'source';checkout.mkdir()
            archive=subprocess.check_output(['git','archive','--format=tar',source['workerxy_revision']],cwd=ROOT)
            with tarfile.open(fileobj=io.BytesIO(archive)) as stream:stream.extractall(checkout,filter='data')
            built=Path(temporary)/'wheels'
            subprocess.run(['uv','build','--wheel','--out-dir',str(built),str(checkout)],
                           env=dict(os.environ,SOURCE_DATE_EPOCH='315532800'),check=True)
            wheel=next(built.glob('*.whl'))
        if sha(wheel)!=source['wheel_sha256']:raise ValueError('WorkerXY wheel differs from the committed source pin')
        shutil.copyfile(wheel,context/'wheels'/wheel.name)
        roles=['cli',*(['tui'] if args.with_tui else []),*(['streamlit'] if args.with_streamlit else [])]
        for role in roles:
            reference='workerxy-'+role+':'+source['workerxy_version']
            archive=output/(role+'.oci.tar');metadata=output/(role+'.metadata.json')
            subprocess.run(['docker','buildx','build','--platform=linux/amd64','--provenance=false','--target',role,
                '--label','org.opencontainers.image.version='+source['workerxy_version'],
                '--label','org.opencontainers.image.revision='+source['workerxy_revision'],
                '--label','org.workerxy.packaging.revision='+revision,
                '--label','org.workerxy.wheel.sha256='+source['wheel_sha256'],
                '--label','org.workerxy.interface='+role,
                '--build-arg','SOURCE_DATE_EPOCH=1795219200','--metadata-file',str(metadata),
                '--output','type=oci,name='+reference+',dest='+str(archive)+',rewrite-timestamp=true',str(context)],check=True)
            subprocess.run(['docker','load','-i',str(archive)],check=True,stdout=subprocess.DEVNULL)
            digest=json.loads(metadata.read_text())['containerimage.digest']
            report['images'][role]={'reference':reference,'manifest_digest':digest,'archive':archive.name,'sha256':sha(archive)}
            subprocess.run(['docker','run','--rm','--network','none','--read-only','--cap-drop','ALL',
                '--security-opt','no-new-privileges',digest,'--help'],check=True,timeout=30)
        shutil.copyfile(ROOT/'compose.interfaces.yaml',output/'compose.interfaces.yaml')
        (output/'scripts').mkdir();shutil.copyfile(ROOT/'scripts/workerxy-interfaces',output/'scripts/workerxy-interfaces')
        (output/'scripts/workerxy-interfaces').chmod(0o755)
        shutil.copyfile(ROOT/'docs/deployment/INTERFACES.md',output/'README.md')
        if fingerprints!={name:sha(ROOT/name) for name in names}:
            raise ValueError('Interface build inputs changed during the build; no complete bundle is published')
        (output/'build.json').write_text(json.dumps(report,indent=2)+'\n')
        (output/'SHA256SUMS').write_text(''.join(sha(p)+'  '+p.relative_to(output).as_posix()+'\n'
            for p in sorted(output.rglob('*')) if p.is_file() and p.name!='SHA256SUMS'))
    print(json.dumps(report))


if __name__=='__main__':main()
