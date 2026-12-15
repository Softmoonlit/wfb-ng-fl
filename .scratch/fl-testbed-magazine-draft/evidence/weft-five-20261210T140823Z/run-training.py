#!/usr/bin/env python3
"""执行已冻结的五端 CIFAR-10 真机实验区组，按尝试保存证据。"""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import math
import os
from pathlib import Path
import runpy
import shlex
import statistics
from tempfile import TemporaryDirectory
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.request

BATCH = Path(__file__).resolve().parent
MODEL = BATCH.parents[1] / 'models/cifar10-resnet18-seed7.pt'
HOSTS = tuple(f'fl{i:02d}' for i in range(6))
NODES = [1, 2, 3, 4, 5]
RELEASE = '/srv/wfb-ng-fl/releases/weft-five-20261210T140823Z'
SSH = ('ssh', '-T', '-oBatchMode=yes', '-oConnectTimeout=5', '-oStrictHostKeyChecking=yes')
BASE = 'http://127.0.0.1:9090/api/v1/'
FIXED = dict(channel=149, radio_txpower_dbm=18)
ORDER = ((1, 'high'), (1, 'low-mcs'), (1, 'third'), (2, 'third'), (2, 'low-mcs'), (2, 'high'))
AUDIT = r'''
import hashlib,json,os,socket,struct,subprocess,sys,tempfile
from pathlib import Path


def export_client_archive(archive, job_id, node_id):
    receipt=json.loads((archive/'evidence_manifest.json').read_text())
    assert receipt['job_id']==job_id and receipt['node_id']==node_id,receipt
    for filename, fact in receipt['files'].items():
        path=archive/filename
        assert path.resolve().is_relative_to(archive)
        assert path.stat().st_size==fact['size_bytes'],filename
        with path.open('rb') as stream:
            digest=hashlib.sha256()
            for chunk in iter(lambda: stream.read(1024*1024), b''):
                digest.update(chunk)
        assert digest.hexdigest()==fact['sha256'],filename
    subprocess.run(['tar','-C',str(archive),'-cf','-','.'],check=True)


def export_retained_evidence(sandbox, unit, job_id, node_id):
    from wfb_ng.fl import evidence

    failure=json.loads((sandbox/'evidence_error.json').read_text())
    assert failure['job_id']==job_id and failure['run_id']==job_id,failure
    oversized_log=next(name for name in ('role_service.log','uftpd.log') if
                       failure['error'].endswith('证据超过大小上限: '+name))
    log_size=(sandbox/oversized_log).stat().st_size
    assert evidence.MAX_EVIDENCE_FILE_BYTES<log_size<=64*1024**2,log_size
    receipt=subprocess.check_output(['journalctl','-b','-q','-u',unit,'-o','cat',
                                     '--grep',f'回收作业 {job_id} '],text=True)
    messages=receipt.splitlines()
    assert len(messages)==1 and messages[0].endswith(f'回收作业 {job_id} 资源 (exit_code=0)'),receipt
    # 保留原始错误凭据。扩大上限仅作用于离线导出进程。
    evidence.ROOT_FILES += ('evidence_error.json',)
    evidence.MAX_EVIDENCE_FILE_BYTES=64*1024**2
    with tempfile.TemporaryDirectory(prefix='weft-retained-evidence-') as destination:
        archive=evidence.archive_client_evidence(str(sandbox), destination, run_id=job_id,
                                                 job_id=job_id, node_id=node_id,
                                                 lifecycle_outcome='succeeded', returncode=0)
        export_client_archive(Path(archive), job_id, node_id)


host,mode=sys.argv[1:3]
assert socket.gethostname()==host
role='server' if host=='fl00' else 'client'
unit=f'wfb-fl-{role}-daemon.service'
parent=Path('/srv/wfb-ng-fl')/role
log=parent/'wfb_uplink.log'
if mode=='client-evidence':
    assert host!='fl00'
    job_id=sys.argv[3]
    archive=Path('/var/lib/wfb-ng-fl/evidence')/job_id
    if archive.is_dir():
        export_client_archive(archive, job_id, int(host[2:]))
    else:
        export_retained_evidence(parent/f'job_{job_id}', unit, job_id, int(host[2:]))
    raise SystemExit
if mode=='export':
    dev,ino,offset=map(int,sys.argv[3:6]); st=log.stat()
    assert (st.st_dev,st.st_ino)==(dev,ino) and st.st_size>=offset
    with log.open('rb') as stream:
        stream.seek(offset)
        remaining=st.st_size-offset
        while remaining:
            block=stream.read(min(remaining,1048576))
            assert block
            sys.stdout.buffer.write(block)
            remaining-=len(block)
    raise SystemExit
manifest=Path('/srv/wfb-ng-fl/releases/weft-five-20261210T140823Z/manifest.json')
assert hashlib.sha256(manifest.read_bytes()).hexdigest()==sys.argv[3]
modules=json.loads(manifest.read_text())['modules']
install=Path('/usr/local/lib/python3.10/dist-packages/wfb_ng/fl')
for name,digest in modules.items():
    assert hashlib.sha256((install/name).read_bytes()).hexdigest()==digest,name
run=lambda *argv: subprocess.check_output(argv,text=True).strip()
pid=run('systemctl','show',unit,'--value','-p','MainPID')
assert int(pid)>0
native,=run('pgrep','-P',pid,'-x','wfb_v6_uplink').splitlines()
cmdline=Path('/proc',native,'cmdline').read_text().split('\0')[:-1]
expected_native=json.loads(manifest.read_text())['native_sha256']
assert hashlib.sha256(Path('/proc',native,'exe').read_bytes()).hexdigest()==expected_native
assert cmdline[cmdline.index('--fec-k')+1]=='8' and cmdline[cmdline.index('--fec-n')+1]=='12'
if host=='fl00':
    assert cmdline[cmdline.index('--grant-duration-ms')+1]=='30'
    assert cmdline[cmdline.index('--guard-interval-ms')+1]=='5'
iface,=[p.name for p in Path('/sys/class/net').iterdir()
        if (p/'device/driver').exists() and (p/'device/driver').resolve().name=='rtl88xxau_wfb']
iw=run('iw','dev',iface,'info')
bw,power,mcs=map(int,sys.argv[4:7])
assert 'type monitor' in iw and 'channel 149 (5745 MHz)' in iw and f'width: {bw} MHz' in iw,iw
assert f'txpower {-power}.00 dBm' in iw,iw
port=int(cmdline[cmdline.index('--radio-control-port')+1])
with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as control:
    control.settimeout(3)
    control.connect(('127.0.0.1',port))
    control.send(struct.pack('!IB',0x57454654,3))
    fec=struct.unpack('!II2B',control.recv(32))
    assert fec==(0x57454654,0,8,12),fec
    control.send(struct.pack('!IB',0x57454654,4))
    radio=struct.unpack('!II7B',control.recv(32))
    assert radio[:2]==(0x57454654,0) and radio[4:7]==(0,bw,mcs),radio
power=run('nvpmodel','-q')
assert power=='NV Power Mode: 15W\n0',power
limits = {
    '/sys/devices/platform/17000000.gpu/devfreq_dev/max_freq': 612000000,
    '/sys/kernel/nvpmodel_clk_cap/emc': 2133000000,
    '/sys/devices/system/cpu/online': '0-5',
    '/sys/kernel/debug/bpmp/debug/clk/emc/mrq_rate_locked': 0,
}
limits.update({f'/sys/devices/system/cpu/cpu{i}/cpufreq/scaling_max_freq': 1497600
               for i in range(6)})
readback = {name: Path(name).read_text().strip() for name in limits}
assert readback == {name: str(value) for name,value in limits.items()},readback
space=os.statvfs(parent); avail=space.f_bavail*space.f_frsize
assert avail>=1536*1024**2, avail
st=log.stat()
print(json.dumps(dict(host=host,radio=iw,radio_readback=radio,fec_readback=fec,
                     nvpmodel=power,power_readback=readback,native_cmdline=cmdline,native_pid=native,
                     native_sha256=expected_native,available=avail,log_cursor=[st.st_dev,st.st_ino,st.st_size])))
'''


def request(endpoint, payload=None, timeout=10):
    headers = {} if payload is None else {'Content-Type': 'application/json'}
    data = None if payload is None else json.dumps(payload).encode()
    try:
        with urllib.request.urlopen(urllib.request.Request(BASE+endpoint, data=data, headers=headers),
                                    timeout=timeout) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f'{endpoint}: HTTP {exc.code}: {exc.read(8192).decode(errors="replace")}') from exc


def document(path, value):
    with path.open('x') as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
        stream.write('\n')


def require_ready():
    status = request('status')
    assert status['server_state']=='IDLE' and status['active_job'] is None, status['server_state']
    online = sorted(int(key) for key,node in status['nodes'].items() if node['readiness']!='OFFLINE')
    assert online==NODES,online
    for i in NODES:
        node=status['nodes'][str(i)]
        assert node['readiness']=='READY' and node['reported_state']=='IDLE' and node['last_heartbeat_ago_seconds']<8, node
    return status


def board(host, *arguments, stdout=None):
    args = ['sudo','-n','/usr/bin/python3','-I','-B','-c',AUDIT,host,*map(str,arguments)]
    cmd = args if host=='fl00' else [*SSH,host,shlex.join(args)]
    return subprocess.run(cmd, stdout=subprocess.PIPE if stdout is None else stdout,
                          check=True, timeout=90).stdout


def audit(path, radio, release_sha):
    before = require_ready()
    patch = {**FIXED, **radio}
    if any(before['radio'][key] != val for key, val in patch.items()):
        result = request('radio/reconfigure', dict(confirmed=True,target_nodes=NODES,patch=patch), timeout=120)
        document(path/'reconfigure.json', result)
    after = require_ready()
    assert all(after['radio'][key]==val for key,val in patch.items()), after['radio']
    assert after['radio']['fec_k']==8 and after['radio']['fec_n']==12 and after['radio']['guard_interval']=='long'
    document(path/'before.json', after)
    calls = ((host, 'audit', release_sha, patch['bandwidth_mhz'], patch['radio_txpower_dbm'],
              patch['downlink_mcs'] if host=='fl00' else patch['uplink_mcs']) for host in HOSTS)
    with ThreadPoolExecutor(max_workers=6) as pool:
        boards = list(pool.map(lambda params: json.loads(board(*params)), calls))
    document(path/'boards.json', boards)
    return boards


def collect_native(path, boards):
    def export(row):
        with (path/(row['host']+'-native.log')).open('xb') as stream:
            board(row['host'], 'export', *row['log_cursor'], stdout=stream)
    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(export,boards))


def collect_client_evidence(path, job_id, *, complete_partial=False):
    def export(host):
        target=path/(host+'-role-evidence.tar')
        if complete_partial and target.is_file() and target.stat().st_size:
            return
        with TemporaryDirectory(prefix='.role-evidence-', dir=path) as staging:
            staged=Path(staging)/target.name
            with staged.open('xb') as stream:
                board(host, 'client-evidence', job_id, stdout=stream)
            if complete_partial and target.is_file():
                target.rename(path/(target.name+'.incomplete'))
            os.link(staged,target)
    with ThreadPoolExecutor(max_workers=5) as pool:
        list(pool.map(export, HOSTS[1:]))


def retained_sandboxes(path):
    hosts = []
    for archive_path in sorted(path.glob('fl*-role-evidence.tar')):
        with tarfile.open(archive_path) as archive:
            if './evidence_error.json' in archive.getnames():
                hosts.append(archive_path.name.split('-', 1)[0])
    return hosts


def round_evidence(rows):
    results = []
    first = rows[0]['timeline']['t_pub'] if rows else None
    for row in rows:
        timeline = row['timeline']
        pub, down, all_at, evaluation = (timeline[key] for key in ('t_pub','t_dl_done','all_max','t_eval_done'))
        accepted = timeline['t_accept']
        training = {x['node_id']:x for x in row['training']}
        assert set(accepted)=={str(i) for i in NODES} and all_at==max(accepted.values())
        assert set(training)==set(NODES) and pub<=down<=all_at<=evaluation
        assert all(training[i]['sample_count']==10_000 for i in NODES)
        train = statistics.median(training[i]['training_duration_seconds'] for i in NODES)
        uplink = (all_at-down)-train
        assert uplink>=0
        accuracy = row['metrics']['accuracy']
        assert math.isfinite(accuracy) and 0<=accuracy<=1
        results.append(dict(round=row['round_index'], timeline=timeline, training=training,
                            model_downlink_seconds=down-pub, local_training_seconds=train,
                            uplink_all_seconds=uplink, aggregation_evaluation_seconds=evaluation-all_at,
                            total_seconds=evaluation-pub, elapsed_minutes=(evaluation-first)/60,
                            test_accuracy=accuracy))
    return results


def run_one(root, block, name, freeze, release_sha, rounds):
    job_id = f'weft-five-{root.name}-b{block}-{name}'
    path = root / job_id
    path.mkdir()
    job = dict(job_id=job_id, run_id=job_id, target_nodes=NODES, model_path=str(MODEL),
               model_size_bytes=44_770_302, model_sha256=freeze['model_sha256'], rounds=rounds,
               live_observation=False, server_http_port=18080, uftp_port=1144)
    document(path/'job.json', job)
    boards = audit(path, freeze['profiles'][name], release_sha)
    try:
        accepted = request('jobs/start', job, timeout=freeze['preparation_timeout_seconds']+20)
    except (RuntimeError, OSError) as exc:
        document(path/'start-error.json', dict(error=str(exc)))
        document(path/'status-after-start-error.json', request('status'))
        collect_native(path, boards)
        raise
    document(path/'accepted.json', accepted)
    assert accepted['status']=='accepted' and accepted['job_id']==job_id, accepted
    deadline = time.monotonic()+rounds*freeze['round_timeout_seconds']+freeze['io_timeout_seconds']+90
    last = None
    with (path/'status.jsonl').open('x', buffering=1) as log:
        while time.monotonic()<deadline:
            status=request('status')
            recent=status['recent_job']
            current=status['active_job'] or recent
            key=(status['server_state'],current.get('current_round'),current.get('server_phase'),
                 current.get('execution_result'),current.get('recovery_state')) if current else None
            if key!=last:
                log.write(json.dumps(dict(wall=time.time(),status=status),ensure_ascii=False)+'\n')
                last=key
            if recent and recent['job_id']==job_id and recent.get('recovery_state') in ('ready','blocked','unconfirmed'):
                break
            time.sleep(5)
        else:
            raise TimeoutError(f'{job_id} 无法确认终态，日志在 {path}')
    document(path/'terminal.json', status)
    collect_native(path, boards)
    subprocess.run([sys.executable, '-B', str(BATCH/'summarize-receivers.py'), str(path)], check=True, timeout=40)
    summary = recent.get('summary',{})
    evidence = round_evidence([row for row in summary.get('rounds',[]) if row.get('completed', True)])
    document(path/'rounds.json', evidence)
    if recent['recovery_state']=='ready':
        collect_client_evidence(path, job_id)
    execution=recent.get('execution_result')
    if execution == 'succeeded' and root.name == 'formal':
        hosts = retained_sandboxes(path)
        if hosts:
            subprocess.run([sys.executable, '-B', str(BATCH/'relocate-retained-sandboxes.py'), job_id, *hosts],
                           check=True, timeout=900)
    print(json.dumps(dict(job_id=job_id, profile=name, block=block, execution=execution,
                          recovered=recent['recovery_state'], rounds=len(evidence), planned_rounds=rounds,
                          reason=recent.get('reason'))),flush=True)
    assert recent['recovery_state']=='ready',recent.get('recovery_error')
    return evidence


def resume_after_evidence_limit(root, freeze, release_sha):
    paths = [root / f'weft-five-formal-b{block}-{name}' for block, name in ORDER]
    started = [path for path in paths if path.exists()]
    assert started and started == paths[:len(started)], started
    pending = started[-1]
    status = require_ready()
    before = json.loads((pending/'terminal.json').read_text())['recent_job']
    recent = status['recent_job']
    assert recent['job_id'] == before['job_id'] == pending.name
    assert recent['recovery_state'] == before['recovery_state'] == 'ready'
    assert recent['execution_result'] == before['execution_result'] == 'succeeded'
    assert recent['rounds_completed'] == before['rounds_completed'] == 8
    collect_client_evidence(pending, recent['job_id'], complete_partial=True)
    oversized_evidence = retained_sandboxes(pending)
    assert oversized_evidence, '缺少归档超限凭据，停止余下作业'
    print(json.dumps(dict(job_id=pending.name, recovered_evidence=oversized_evidence),
                     ensure_ascii=False), flush=True)
    verify = runpy.run_path(str(BATCH/'verify-delivery.py'))['verify_attempt']
    for path, (_, profile) in zip(started, ORDER):
        verify(path, profile, freeze, 8)
    for block, profile in ORDER[len(started):]:
        run_one(root, block, profile, freeze, release_sha, 8)


def main():
    args = sys.argv[1:]
    if args not in ([], ['--one-round'], ['--resume-after-evidence-limit']):
        raise SystemExit('用法：run-training.py [--one-round | --resume-after-evidence-limit]')
    check = args == ['--one-round']
    freeze = json.loads((BATCH/'freeze.json').read_text())
    assert hashlib.sha256(MODEL.read_bytes()).hexdigest()==freeze['model_sha256']
    release_sha = hashlib.sha256((BATCH/'training-release-manifest.json').read_bytes()).hexdigest()
    root = BATCH / ('qualification' if check else 'formal')
    if args == ['--resume-after-evidence-limit']:
        assert (BATCH/'formal.exit').read_text().strip() == '1'
        resume_after_evidence_limit(root, freeze, release_sha)
        return
    root.mkdir(exist_ok=False)
    if check:
        assert len(run_one(root,0,'high',freeze,release_sha,1))==1
    else:
        qualification=BATCH/'qualification/weft-five-qualification-b0-high/rounds.json'
        assert len(json.loads(qualification.read_text()))==1
        for block, name in ORDER:
            run_one(root,block,name,freeze,release_sha,8)


if __name__=='__main__':
    main()
