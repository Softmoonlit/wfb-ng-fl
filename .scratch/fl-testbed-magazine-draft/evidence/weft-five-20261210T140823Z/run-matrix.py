#!/usr/bin/env python3
"""按固定五端顺序执行 WEFT 等量通信预试。"""
import json
from pathlib import Path
import subprocess
import time


BATCH = Path(__file__).resolve().parent
REPO = Path('/home/fl/projects/wfb-ng-fl')
ROOT = REPO / '.scratch/fl-testbed-magazine-draft'
RELEASE = '/srv/wfb-ng-fl/releases/heartbeat-e81c4f69eaa2-20261112T061928Z'
BASE = [
    'python3', '-B', str(BATCH / 'bundle/runner.py'),
    '--output', str(BATCH / 'runs'),
    '--payload', str(ROOT / 'models/cifar10-resnet18-seed7.pt'),
    '--model-manifest', str(ROOT / 'evidence/profile2-bandwidth-20mhz-20261112/model-manifest-input.json'),
    '--channel', '149', '--native-sha', '5315ce267446a02c2f124cd4676e686290dcf0352377bd346354f5fc210f9d5f',
    '--release-commit', 'e81c4f69eaa25d70d97d5bea35e7e332e967d305', '--release-root', RELEASE,
]
# 18,000 kbps 是 HT40 DL MCS3 和 MCS4 共同允许的注入速率。
PROFILES = (
    ('high', 40, 4, 5, 18000),
    ('low-mcs', 40, 3, 4, 18000),
    ('ht20', 20, 4, 5, 8000),
)


def succeeded(path):
    with path.open() as stream:
        for line in stream:
            result = json.loads(line)
            if result.get('phase') == 'result':
                return all(result.get(key) is True for key in ('transfer_verified', 'cleanup_ok', 'restore_ok'))
    return False


def run_profile(profile, width, dl, ul, rate):
    for repeat in (1, 2):
        run_id = f'weft05-20261210T140823Z-{profile}-r{repeat}'
        argv = [*BASE, '--run-id', run_id, '--bandwidth-mhz', str(width),
                '--downlink-mcs', str(dl), '--uplink-mcs', str(ul), '--uftp-rate-kbps', str(rate)]
        plan = json.loads(subprocess.check_output(argv, text=True, timeout=12))
        assert plan['nodes'] == [1, 2, 3, 4, 5] and plan['bytes'] == 44_770_302
        with (BATCH / f'{run_id}.log').open('x') as log:
            result = subprocess.run([*argv, '--execute', '--reviewed-sha', plan['bundle_sha256']],
                                    stdout=log, stderr=subprocess.STDOUT, timeout=1400)
        progress = BATCH / 'runs' / run_id / 'progress.jsonl'
        passed = result.returncode == 0 and progress.is_file() and succeeded(progress)
        print(json.dumps(dict(profile=profile, repeat=repeat, run_id=run_id, passed=passed)), flush=True)
        if not passed:
            return False
    return True


def main():
    # 初始闭环完整结束后才允许后续运行重新配置空口。
    initial = BATCH / 'runs/weft05-20261210T140823Z-p1-r1/progress.jsonl'
    deadline = time.monotonic() + 1400
    while time.monotonic() < deadline:
        with initial.open() as stream:
            final = next((row for row in map(json.loads, stream) if row.get('phase') == 'result'), None)
        if final is not None:
            break
        time.sleep(5)
    else:
        raise TimeoutError('基线预测试未在编排期限内结束')
    assert final['cleanup_ok'] and final['restore_ok'], final
    for profile in PROFILES:
        if not run_profile(*profile):
            raise SystemExit(f'{profile[0]} 未完成连续两次预测试')


if __name__ == '__main__':
    main()
