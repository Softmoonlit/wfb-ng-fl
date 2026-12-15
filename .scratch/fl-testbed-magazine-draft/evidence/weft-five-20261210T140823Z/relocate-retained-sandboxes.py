#!/usr/bin/env python3
"""迁移已结束作业的保留沙箱，并逐文件验证副本。"""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tarfile
from urllib.request import urlopen

BATCH = Path(__file__).resolve().parent
ARCHIVE = Path('/srv/wfb-ng-fl/archives/weft-five-20261210T140823Z')
SSH = ('ssh', '-T', '-oBatchMode=yes', '-oConnectTimeout=5', '-oStrictHostKeyChecking=yes')
REMOTE = r'''
import hashlib,json,os,shutil,socket,subprocess,sys
from pathlib import Path
host,job_id,mode=sys.argv[1:4]
assert socket.gethostname()==host
assert job_id in ('weft-five-formal-b1-third','weft-five-formal-b2-third','weft-five-formal-b2-low-mcs','weft-five-formal-b2-high')
parent=Path('/srv/wfb-ng-fl/client')
root=parent/f'job_{job_id}'
assert root.is_dir() and not root.is_symlink()
failure=json.loads((root/'evidence_error.json').read_text())
assert failure['job_id']==job_id and failure['run_id']==job_id
assert failure['error'] in ('证据超过大小上限: role_service.log','证据超过大小上限: uftpd.log'),failure
if mode=='reclaim':
    recovered=subprocess.check_output(['journalctl','-b','-q','-u','wfb-fl-client-daemon.service','-o','cat',
                                       '--grep',f'回收作业 {job_id} '],text=True).splitlines()
    assert len(recovered)==1 and recovered[0].endswith(f'回收作业 {job_id} 资源 (exit_code=0)'),recovered
if mode=='export':
    subprocess.run(['tar','-C',str(root),'-cf','-','.'],check=True)
    raise SystemExit
manifest={}
for path in sorted(root.rglob('*')):
    assert not path.is_symlink() and (path.is_dir() or path.is_file()),path
    if path.is_file():
        with path.open('rb') as stream:
            digest=hashlib.sha256()
            for chunk in iter(lambda: stream.read(1024*1024), b''): digest.update(chunk)
        manifest[str(path.relative_to(root))]=[path.stat().st_size,digest.hexdigest()]
if mode=='reclaim':
    assert manifest==json.load(sys.stdin), '保留目录与归档的内容不一致'
    shutil.rmtree(root)
space=os.statvfs(parent)
print(json.dumps(dict(host=host,job_id=job_id,files=manifest,available=space.f_bavail*space.f_frsize)))
'''


def board(host, job_id, mode, **kwargs):
    sudo = ('sudo', '-n', '/usr/bin/python3', '-I', '-B', '-c', REMOTE, host, job_id, mode)
    return subprocess.run([*SSH, host, shlex.join(sudo)], check=True, **kwargs)


def relocate(job_id, host):
    path = ARCHIVE / job_id / host
    path.mkdir(parents=True, exist_ok=True)
    receipt = path / 'reclaimed.json'
    if receipt.exists():
        return
    source = json.loads(board(host, job_id, 'manifest', stdout=subprocess.PIPE, timeout=180).stdout)
    destination = path / 'sandbox.tar'
    with destination.open('xb') as stream:
        board(host, job_id, 'export', stdout=stream, timeout=700)
        stream.flush()
        os.fsync(stream.fileno())
    files = {}
    with tarfile.open(destination, 'r:') as archive:
        for entry in archive:
            if entry.isdir():
                continue
            assert entry.isfile() and entry.name.startswith('./'), entry.name
            with archive.extractfile(entry) as stream:
                digest = hashlib.sha256()
                for chunk in iter(lambda: stream.read(1024*1024), b''):
                    digest.update(chunk)
            files[entry.name[2:]] = [entry.size, digest.hexdigest()]
    assert files == source['files'], (job_id, host)
    with (path / 'verified.json').open('x') as stream:
        json.dump(source, stream, ensure_ascii=False, indent=2)
        stream.flush()
        os.fsync(stream.fileno())
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    after = json.loads(board(host, job_id, 'reclaim', input=json.dumps(files).encode(),
                             stdout=subprocess.PIPE, timeout=180).stdout)
    records = dict(archive=str(destination), file_count=len(files),
                   archived_bytes=sum(item[0] for item in files.values()), available=after['available'])
    with receipt.open('x') as stream:
        json.dump(records, stream, ensure_ascii=False, indent=2)
    print(job_id, host, records, flush=True)


def main(job_id, hosts):
    attempt = BATCH / 'formal' / job_id
    status = json.loads((attempt / 'terminal.json').read_text())
    job = status['recent_job']
    assert status['server_state'] == 'IDLE' and job['job_id'] == job_id
    assert job['execution_result'] == 'succeeded' and job['recovery_state'] == 'ready'
    assert job['rounds_completed'] == 8
    with urlopen('http://127.0.0.1:9090/api/v1/status', timeout=5) as response:
        current = json.load(response)
    assert current['server_state'] == 'IDLE' and current['active_job'] is None
    assert current['recent_job']['job_id'] == job_id and current['recent_job']['recovery_state'] == 'ready'
    for host in hosts:
        assert host in {f'fl{i:02d}' for i in range(1, 6)}
        with tarfile.open(attempt / f'{host}-role-evidence.tar') as archive:
            with archive.extractfile('./evidence_error.json') as stream:
                assert json.load(stream)['job_id'] == job_id
    with ThreadPoolExecutor(max_workers=len(hosts)) as pool:
        list(pool.map(lambda host: relocate(job_id, host), hosts))


if __name__ == '__main__':
    main(sys.argv[1], sys.argv[2:])
