#!/usr/bin/env python3
"""通过管理网部署校验过的 CIFAR-10 和 Jetson 训练依赖。"""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import shlex
import subprocess
import tarfile


BATCH = Path(__file__).resolve().parent
DATASET = Path('/home/fl/.local/share/Trash/files/resnet/data/cifar10/cifar-10-python.tar.gz')
DATASET_SHA = '6d958be074577803d12ecdefd02955f39262c83c16fe9348329d7fe0b5c001ce'
TORCH = Path('/home/fl/torch-2.5.0a0+872d972e41.nv24.08-cp310-cp310-linux_aarch64.whl')
VISION = Path('/home/fl/torchvision-0.20.0a0+afc54f7-cp310-cp310-linux_aarch64.whl')
CACHE = Path('/srv/wfb-ng-fl/install-cache')
PINNED = {
    TORCH: '6f75fd2d2ef840ede1a90dbcf40a5458214bee26cc803fa510cda2e8978d972a',
    VISION: 'e7c1f76f2eb085eff8284cc71f0198d79b6bd1360646b7298f0a2b7103096dc0',
}
FILES = ('batches.meta', *(f'data_batch_{i}' for i in range(1, 6)), 'test_batch')
SSH = ('ssh', '-oBatchMode=yes', '-oConnectTimeout=5', '-oStrictHostKeyChecking=yes',
       '-oControlMaster=no', '-oControlPath=none')
REMOTE_SETUP = r'''
import hashlib,json,os,shutil,socket,subprocess,sys
from pathlib import Path
host,stage_name=sys.argv[1:]
assert socket.gethostname()==host
stage=Path(stage_name)
metadata=json.loads((stage/'manifest.json').read_text())
root=Path('/srv/wfb-ng-fl/cifar-10-batches-py')
for name,expected in metadata['files'].items():
    path = stage/name
    with path.open('rb') as stream:
        h=hashlib.sha256()
        for block in iter(lambda: stream.read(4*1024*1024), b''): h.update(block)
    assert h.hexdigest()==expected, name
if root.exists():
    for name,digest in metadata['files'].items():
        if name.startswith('data/'):
            assert hashlib.sha256((root/Path(name).name).read_bytes()).hexdigest()==digest, name
else:
    shutil.copytree(stage/'data', root)
pip=['/usr/bin/python3','-I','-B','-m','pip','install','--no-index','--no-deps','--no-cache-dir','--disable-pip-version-check']
if host=='fl03':
    library,=sorted(stage.glob('*.deb'))
    subprocess.run(['dpkg','-i',str(library)],check=True)
wheels=sorted(stage.glob('*.whl'))
if wheels:
    subprocess.run([*pip,*map(str,wheels)],check=True)
probe="""import json,torch,torchvision
assert torch.__version__ == '2.5.0a0+872d972e41.nv24.08'
assert torchvision.__version__ == '0.20.0a0+afc54f7'
assert torch.cuda.is_available() and torch.version.cuda == '12.6'
x=torch.eye(2, device='cuda'); assert (x @ x).sum().item() == 2.0
print(json.dumps(dict(torch=torch.__version__, torchvision=torchvision.__version__, cuda=torch.version.cuda, cudnn=torch.backends.cudnn.version(), gpu=torch.cuda.get_device_name(0))))"""
subprocess.run(['/usr/bin/python3','-I','-B','-c',probe],check=True)
space=os.statvfs(root)
print(json.dumps(dict(host=host,data=str(root),available_before_stage_removal=space.f_frsize*space.f_bavail)))
'''


def sha(path):
    h = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(4 * 1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def deploy(host, data_path, data_digests):
    packages = [] if host == 'fl00' else [VISION]
    if host == 'fl03':
        packages += [TORCH, *sorted(CACHE.glob('*.deb')), *sorted(CACHE.glob('*.whl'))]
    base = [] if host == 'fl00' else [*SSH, host]
    stage = subprocess.check_output([*base, 'mktemp', '-d', '/var/tmp/weft-cifar.XXXXXXXX'], text=True,
                                    timeout=10).strip()
    assert stage.startswith('/var/tmp/weft-cifar.')
    packed = {**data_digests, **{p.name: PINNED[p] if p in PINNED else sha(p) for p in packages}}
    manifest = BATCH / f'{host}-training-env-manifest.json'
    with manifest.open('x') as stream:
        json.dump(dict(dataset_sha256=DATASET_SHA, files=packed), stream, indent=2)
    with subprocess.Popen([*base, 'tar', '-xf', '-', '-C', stage], stdin=subprocess.PIPE) as sink:
        with tarfile.open(mode='w|', fileobj=sink.stdin) as archive:
            archive.add(manifest, 'manifest.json')
            for filename in FILES:
                archive.add(data_path / filename, f'data/{filename}')
            for package in packages:
                archive.add(package, package.name)
        sink.stdin.close()
        if sink.wait(timeout=30):
            raise RuntimeError(f'{host} 接收暂存文件失败')
    remote = ['sudo', '-n', '/usr/bin/python3', '-I', '-B', '-c', REMOTE_SETUP, host, stage]
    argv = remote if not base else [*base, shlex.join(remote)]
    with (BATCH / f'{host}-training-env.log').open('x') as log:
        subprocess.run(argv, stdout=log, stderr=subprocess.STDOUT, check=True, timeout=600)
    subprocess.run([*base, 'rm', '-rf', '--', stage], check=True, timeout=12)
    print(host, 'CIFAR-10 与 CUDA 已验证', flush=True)


def main():
    assert sha(DATASET) == DATASET_SHA
    assert all(sha(path) == expected for path, expected in PINNED.items())
    data_path = BATCH / 'cifar-data-stage'
    data_path.mkdir()
    with tarfile.open(DATASET, 'r:gz') as archive:
        for filename in FILES:
            member = archive.getmember(f'cifar-10-batches-py/{filename}')
            assert member.isfile()
            source = archive.extractfile(member)
            with source, (data_path / filename).open('xb') as target:
                while chunk := source.read(4 * 1024 * 1024):
                    target.write(chunk)
    data_digests = {f'data/{name}': sha(data_path/name) for name in FILES}
    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(lambda i: deploy(f'fl{i:02d}', data_path, data_digests), range(6)))


if __name__ == '__main__':
    main()
