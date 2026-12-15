#!/usr/bin/env python3
"""在实机作业完成但客户端证据超限时补归档，再按冻结顺序运行剩余作业。"""
import os
from pathlib import Path
import subprocess
import sys
from time import sleep


BATCH = Path(__file__).resolve().parent
FORMAL = BATCH / 'formal'
EXIT = BATCH / 'formal.exit'
PAPER = Path('/home/fl/projects/wfb-fl-paper/.scratch/weft-magazine-restructure')
REPORTS = ('attempts.csv', 'rounds.csv', 'failed-rounds.json', 'figure4.csv', 'figure5.csv')


def run(script, *args):
    subprocess.run([sys.executable, '-B', '-u', str(BATCH / script), *map(str, args)], check=True)


def wait_for_exit():
    pid = int((BATCH / 'training-formal.pid').read_text())
    command = Path('/proc', str(pid), 'cmdline')
    while not EXIT.is_file() or not EXIT.stat().st_size:
        try:
            args = command.read_bytes().split(b'\0')
        except FileNotFoundError:
            if EXIT.is_file() and EXIT.stat().st_size:
                break
            raise RuntimeError('正式采集进程退出后缺少退出记录') from None
        assert os.fsencode(BATCH) in args, args
        sleep(20)
    return EXIT.read_text().strip()


def main():
    if wait_for_exit() == '0':
        return
    assert EXIT.read_text().strip() == '1'
    print('检测到正式采集进程退出，核对是否存在作业证据超限', flush=True)
    run('run-training.py', '--resume-after-evidence-limit')
    previous_reports = BATCH / 'reports-before-evidence-resume'
    previous_reports.mkdir()
    for filename in REPORTS:
        (FORMAL / filename).rename(previous_reports / filename)
    (previous_reports / EXIT.name).write_bytes(EXIT.read_bytes())
    run('summarize-training.py', FORMAL)
    staged_exit = BATCH / '.evidence-resume.exit'
    with staged_exit.open('x') as stream:
        stream.write('0\n')
    staged_exit.replace(EXIT)
    run('verify-delivery.py', BATCH)
    run('publish-delivery.py', BATCH, PAPER)


if __name__ == '__main__':
    main()
