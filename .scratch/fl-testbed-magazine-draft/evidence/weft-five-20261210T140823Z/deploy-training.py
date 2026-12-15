#!/usr/bin/env python3
"""将冻结的五端实验 Python 制品部署到六台同 ABI 节点。"""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import re
import shlex
import subprocess
import tarfile
import urllib.request

BATCH = Path(__file__).resolve().parent
REPO = BATCH.parents[3]
RELEASE = '/srv/wfb-ng-fl/releases/weft-five-20261210T140823Z'
NODES = tuple(f'fl{i:02d}' for i in range(6))
SSH = ('ssh', '-T', '-oBatchMode=yes', '-oConnectTimeout=5', '-oStrictHostKeyChecking=yes')
BASELINE = Path('/srv/wfb-ng-fl/releases/heartbeat-e81c4f69eaa2-20261112T061928Z/manifest.json')
TREE = Path('/usr/local/lib/python3.10/dist-packages/wfb_ng/fl')
CIFAR = '/srv/wfb-ng-fl/cifar-10-batches-py'
WORKER = r'''
import hashlib,json,os,re,shutil,socket,subprocess,sys
from pathlib import Path
host,stage_name,release_name,key,mode=sys.argv[1:]
assert socket.gethostname()==host
stage,release=Path(stage_name),Path(release_name)
installed=Path('/usr/local/lib/python3.10/dist-packages/wfb_ng/fl')
base=Path('/srv/wfb-ng-fl/releases/heartbeat-e81c4f69eaa2-20261112T061928Z/manifest.json')
role='server' if host=='fl00' else 'client'
unit=f'wfb-fl-{role}-daemon.service'
assert stage.parent==Path('/var/tmp') and stage.name.startswith('weft-python.')
def sha(p): return hashlib.sha256(p.read_bytes()).hexdigest()
def ctl(*args): return subprocess.check_output(['systemctl',*args],text=True).strip()
def argv():
    pid=int(ctl('show','-p','MainPID','--value',unit))
    assert pid>0
    return Path('/proc',str(pid),'cmdline').read_text().rstrip('\0').split('\0')
assert sha(stage/'manifest.json')==key
m=json.loads((stage/'manifest.json').read_text())
assert sha(base)==m['baseline_manifest_sha256_by_host'][host],host
assert sha(Path('/usr/bin/wfb_v6_uplink'))==m['native_sha256']
for name,digest in m['modules'].items():
    assert re.fullmatch(r'[a-zA-Z0-9_]+\.py',name) and sha(stage/name)==digest,name
if mode=='check':
    assert not release.exists()
    old=json.loads(base.read_text())
    for name,digest in old['files'].items(): assert sha(installed/name)==digest,name
    assert argv()[:5]==['/usr/bin/python3','-I','-B','-m',f'wfb_ng.fl.{role}_daemon']
    assert '--interface' not in argv()
    dataset=Path('/srv/wfb-ng-fl/cifar-10-batches-py')
    assert (dataset/'data_batch_5').is_file() and (dataset/'test_batch').is_file()
    free=os.statvfs(dataset); assert free.f_bavail*free.f_frsize >= 1536*1024**2
    print(json.dumps(dict(host=host,argv=argv(),available=free.f_bavail*free.f_frsize)))
    raise SystemExit
assert mode=='install'
shutil.copytree(stage,release)
backup=release/'backup'; backup.mkdir()
for name in (*m['modules'],'build_identity.json'):
    path=installed/name
    if path.exists(): shutil.copy2(path,backup/name)
previous=argv()
dropin=Path('/etc/systemd/system')/(unit+'.d')/'zzzzzz-weft-five.conf'
config=Path('/etc/wfb-ng-fl/server.json')
assert not dropin.exists()
if host=='fl00': shutil.copy2(config,backup/config.name)
ctl('stop',unit)
try:
    for name in m['modules']: shutil.copy2(release/name,installed/name)
    (installed/'build_identity.json').write_text(json.dumps(m['identity'])+'\n')
    if host=='fl00':
        document=json.loads(config.read_text())
        document.update(m['server'])
        temp=config.with_name('.server-weft-five.json')
        temp.write_text(json.dumps(document,indent=2)+'\n'); os.chmod(temp,config.stat().st_mode & 0o777)
        temp.replace(config)
    else:
        import shlex
        updated=[*previous,'--cifar10-data-dir','/srv/wfb-ng-fl/cifar-10-batches-py']
        assert all(re.fullmatch(r'[a-zA-Z0-9_./:+-]+',word) for word in updated)
        dropin.write_text('[Service]\nExecStart=\nExecStart='+shlex.join(updated)+'\n')
        ctl('daemon-reload')
    ctl('start',unit)
    current=argv()
    assert current==previous if host=='fl00' else current==updated
    for name,digest in m['modules'].items(): assert sha(installed/name)==digest,name
except BaseException:
    ctl('stop',unit)
    for name in (*m['modules'],'build_identity.json'):
        if (backup/name).exists(): shutil.copy2(backup/name,installed/name)
        else: (installed/name).unlink(missing_ok=True)
    if host=='fl00': shutil.copy2(backup/config.name,config)
    else:
        dropin.unlink(missing_ok=True); ctl('daemon-reload')
    ctl('start',unit)
    raise
print(json.dumps(dict(host=host,argv=current,native_sha256=m['native_sha256'],manifest_sha256=key,effective_release=release_name)))
'''


def cli(host, *args):
    cmd = list(args) if host == 'fl00' else [*SSH, host, shlex.join(args)]
    return subprocess.check_output(cmd, text=True, timeout=35).strip()


def main():
    with urllib.request.urlopen('http://127.0.0.1:9090/api/v1/status', timeout=5) as stream:
        status = json.load(stream)
    assert status['server_state'] == 'IDLE' and status['active_job'] is None
    assert all(status['nodes'][str(i)]['readiness'] == 'READY' for i in range(1, 6))
    frozen = json.loads((BATCH/'freeze.json').read_text())
    changed = [
        'client_daemon.py', 'server_daemon.py', 'coordinator.py', 'runtime.py', 'transport.py',
        'cifar10.py', 'cifar10_data.py', 'cifar10_deployment.py', 'cifar10_resnet18.py',
    ]
    # HT20 超出旧速率表，只有本批验收的组合才随实验制品发布。
    if frozen['profiles']['third']['bandwidth_mhz'] == 20:
        changed.append('radio.py')
    paths = {name: REPO/'wfb_ng/fl'/name for name in changed}
    modules = {name: hashlib.sha256(path.read_bytes()).hexdigest() for name, path in paths.items()}
    commit = subprocess.check_output(['git','-C',str(REPO),'rev-parse','HEAD'],text=True).strip()
    baseline_bytes = {host: (BATCH/f'{host}-baseline-manifest.json').read_bytes() for host in NODES}
    canonical = json.loads(baseline_bytes['fl00'])
    assert canonical['commit'] == 'e81c4f69eaa25d70d97d5bea35e7e332e967d305'
    assert all(json.loads(content) == canonical for content in baseline_bytes.values())
    manifest = dict(
        baseline_manifest_sha256_by_host={host: hashlib.sha256(content).hexdigest()
                                          for host, content in baseline_bytes.items()},
        native_sha256='5315ce267446a02c2f124cd4676e686290dcf0352377bd346354f5fc210f9d5f',
        modules=modules, identity=dict(schema_version=1, commit=commit,
        experiment_modules_sha256=hashlib.sha256(json.dumps(modules,sort_keys=True).encode()).hexdigest()),
        server=dict(cifar10_data_dir=CIFAR, algorithm_config={'data_seed': 2026},
        io_timeout_seconds=frozen['io_timeout_seconds'], round_timeout_seconds=frozen['round_timeout_seconds'],
        preparation_timeout_seconds=frozen['preparation_timeout_seconds'],
        **{f'{key}_entry': f'wfb_ng.fl.cifar10_resnet18:{key}_entry' for key in ('client','aggregate','evaluate')}),
    )
    manifest_path = BATCH/'training-release-manifest.json'
    with manifest_path.open('x') as stream:
        json.dump(manifest, stream, indent=2)
    digest = hashlib.sha256(manifest_path.read_bytes()).hexdigest()
    bundle = BATCH/'training-release.tar'
    with tarfile.open(bundle, 'x') as archive:
        archive.add(manifest_path, 'manifest.json')
        for name, path in paths.items():
            archive.add(path,name)
    def stage(host):
        assert cli(host,'hostname') == host
        destination = cli(host,'mktemp','-d','/var/tmp/weft-python.XXXXXXXX')
        argv = ['tar','-xf','-','-C',destination]
        with bundle.open('rb') as source:
            subprocess.run(argv if host=='fl00' else [*SSH,host,shlex.join(argv)],stdin=source,timeout=30,check=True)
        print(cli(host,'sudo','-n','/usr/bin/python3','-I','-B','-c',WORKER,host,destination,RELEASE,digest,'check'),flush=True)
        return destination
    with ThreadPoolExecutor(max_workers=6) as pool:
        destinations = dict(zip(NODES,pool.map(stage,NODES)))
    def install(host):
        result = cli(host,'sudo','-n','/usr/bin/python3','-I','-B','-c',WORKER,host,destinations[host],RELEASE,digest,'install')
        print(result,flush=True)
    # 先完成客户端安装，再启动服务端的新版本准入。
    with ThreadPoolExecutor(max_workers=5) as pool:
        list(pool.map(install,NODES[1:]))
    install(NODES[0])


if __name__=='__main__':
    main()
