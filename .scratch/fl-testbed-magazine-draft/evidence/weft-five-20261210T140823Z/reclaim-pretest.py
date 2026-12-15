#!/usr/bin/env python3
"""核验已成功的五端等量预测试，回收与保留原件一致的副本。"""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import shlex
import subprocess

BATCH = Path(__file__).resolve().parent
MODEL = BATCH.parents[1] / 'models/cifar10-resnet18-seed7.pt'
SSH = ('ssh', '-oBatchMode=yes', '-oConnectTimeout=5', '-oStrictHostKeyChecking=yes')
WORKER = r'''
import hashlib,json,os,socket,stat,sys
from pathlib import Path
assert socket.gethostname()==sys.argv[1]
planned=json.load(sys.stdin)
base=Path('/srv/wfb-ng-fl')
def checked_payload(path, record):
    assert path.resolve()==path and path.is_relative_to(base)
    with os.fdopen(os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK),'rb') as stream:
        metadata=os.fstat(stream.fileno())
        assert stat.S_ISREG(metadata.st_mode) and metadata.st_size==record['bytes']
        digest=hashlib.sha256()
        for block in iter(lambda:stream.read(4*1024*1024),b''): digest.update(block)
        assert digest.hexdigest()==record['sha256']
    return metadata

retained=list((base/'comm-weft05-20261210T140823Z-p1-r1/role/inbox').glob('*/model.bin'))
assert len(retained)==1
checked_payload(retained[0],planned[0])
print(json.dumps(dict(retained=str(retained[0]),sha256=planned[0]['sha256'])),flush=True)
for row in planned:
    root=base/('comm-'+row['run_id'])
    assert root.resolve()==root
    paths=sorted((root/'role/inbox').glob('*/model.bin'))
    paths+=sorted((root/'role/rounds').glob('*/model.bin'))
    paths+=sorted((root/'role/rounds').glob('*/update.bin'))
    matches=[(path,checked_payload(path,row)) for path in paths]
    assert all(path.is_relative_to(root) for path,_ in matches)
    assert len(matches)==3,(root,matches)
    for path,st in matches:
        current=path.stat(follow_symlinks=False)
        assert (current.st_ino,current.st_dev,current.st_ctime_ns)==(st.st_ino,st.st_dev,st.st_ctime_ns)
        path.unlink()
        print(json.dumps(dict(path=str(path),bytes=st.st_size,sha256=row['sha256'])),flush=True)
s=os.statvfs(base)
print(json.dumps(dict(available=s.f_frsize*s.f_bavail)),flush=True)
'''


def main():
    retained = MODEL
    digest = hashlib.sha256(retained.read_bytes()).hexdigest()
    records = []
    for log in sorted((BATCH/'runs').glob('weft05-20261210T140823Z-*/progress.jsonl')):
        if log.parent.name.endswith('-p1-r1'):
            continue  # 每端留存一组预备基线原件。
        with log.open() as stream:
            rows = list(map(json.loads, stream))
        final = rows[-1]
        if final['phase'] != 'result' or not all(final[key] for key in ('transfer_verified', 'cleanup_ok', 'restore_ok')):
            continue
        payload = rows[0]['result']['payload']
        assert payload['sha256'] == digest and payload['size_bytes'] == retained.stat().st_size == 44_770_302
        records.append(dict(run_id=log.parent.name, bytes=payload['size_bytes'], sha256=digest))
    assert records
    with (BATCH/'pretest-reclaim-manifest.json').open('x') as manifest:
        json.dump(dict(retained=str(retained), successful_runs=records), manifest, indent=2)
    def reclaim(node):
        host = f'fl{node:02d}'
        command = shlex.join(['sudo', '-n', '/usr/bin/python3', '-I', '-B', '-c', WORKER, host])
        with (BATCH/f'{host}-pretest-reclaim.jsonl').open('x') as log:
            subprocess.run([*SSH, host, command], stdout=log, input=json.dumps(records),
                           text=True, check=True, timeout=180)
    with ThreadPoolExecutor(max_workers=5) as pool:
        list(pool.map(reclaim, range(1, 6)))


if __name__ == '__main__':
    main()
