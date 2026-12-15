#!/usr/bin/env python3
"""将真实作业证据转换为 Figure 4、Figure 5 和尝试统计的数据表。"""
import csv
import json
from pathlib import Path
from statistics import mean, median
import sys


PROFILES = ('high','low-mcs','third')
STAGES = ('model_downlink_seconds', 'local_training_seconds', 'uplink_all_seconds',
          'aggregation_evaluation_seconds')


def write_csv(path, fields, records):
    with path.open('x', newline='') as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(records)


def main(root):
    attempts, rounds, failures = [], [], []
    for job_file in sorted(root.glob('*/job.json')):
        path = job_file.parent
        job = json.loads(job_file.read_text())
        block, profile = path.name.removeprefix('weft-five-formal-b').split('-', 1)
        terminal_path = path / 'terminal.json'
        terminal = json.loads(terminal_path.read_text())['recent_job'] if terminal_path.exists() else {}
        start_error = path / 'start-error.json'
        start_failure = json.loads(start_error.read_text())['error'] if start_error.is_file() else None
        summary = terminal.get('summary', {})
        by_round = path / 'rounds.json'
        measured = json.loads(by_round.read_text()) if by_round.exists() else []
        identifier = dict(job_id=job['job_id'], block=int(block), profile=profile)
        attempt = dict(**identifier, status=terminal.get('execution_result') or
                       ('start_failed' if start_failure else 'unconfirmed'),
                       reason=terminal.get('reason') or start_failure, recovery=terminal.get('recovery_state'),
                       planned_rounds=job['rounds'], completed_rounds=len(measured),
                       initial_accuracy=summary.get('initial_metrics', {}).get('accuracy'))
        attempts.append(attempt)
        for row in measured:
            rounds.append({**identifier, **{key: row[key] for key in (
                'round', *STAGES, 'total_seconds', 'elapsed_minutes', 'test_accuracy')}})
        failures.extend({**identifier, **row} for row in summary.get('rounds', [])
                        if row.get('completed') is False)
    write_csv(root/'attempts.csv', ('job_id','block','profile','status','reason','recovery',
                                  'planned_rounds','completed_rounds','initial_accuracy'), attempts)
    write_csv(root/'rounds.csv', ('job_id','block','profile','round',*STAGES,'total_seconds',
                                'elapsed_minutes','test_accuracy'), rounds)
    with (root/'failed-rounds.json').open('x') as stream:
        json.dump(failures, stream, ensure_ascii=False, indent=2)
    figure4, figure5 = [], []
    for profile in PROFILES:
        data = [row for row in rounds if row['profile']==profile]
        if data:
            medians = {key: median(row[key] for row in data) for key in STAGES}
            figure4.append(dict(profile=profile, contributing_rounds=len(data), **medians,
                                stacked_seconds=sum(medians.values()),
                                observed_total_median_seconds=median(row['total_seconds'] for row in data)))
        full = [row for row in attempts if row['profile'] == profile
                and row['status'] == 'succeeded' and row['completed_rounds'] == 8]
        if len(full)==2:
            assert {row['block'] for row in full}=={1,2}
            ids = {row['job_id'] for row in full}
            figure5.append(dict(profile=profile,round=0,elapsed_minutes=0,
                                test_accuracy=mean(row['initial_accuracy'] for row in full)))
            for index in range(1,9):
                paired = [row for row in data if row['job_id'] in ids and row['round']==index]
                assert len(paired)==2
                figure5.append(dict(profile=profile,round=index,
                                    elapsed_minutes=mean(row['elapsed_minutes'] for row in paired),
                                    test_accuracy=mean(row['test_accuracy'] for row in paired)))
    write_csv(root/'figure4.csv', ('profile','contributing_rounds',*STAGES,'stacked_seconds',
                                 'observed_total_median_seconds'), figure4)
    write_csv(root/'figure5.csv', ('profile','round','elapsed_minutes','test_accuracy'), figure5)


if __name__=='__main__':
    main(Path(sys.argv[1]))
