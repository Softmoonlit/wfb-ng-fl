#!/usr/bin/env python3
"""从正式作业原始记录复核交付数据。"""
import csv
import json
import math
import subprocess
import sys
import tarfile
from pathlib import Path
from statistics import mean, median

STAGES = ('model_downlink_seconds', 'local_training_seconds', 'uplink_all_seconds',
          'aggregation_evaluation_seconds')
ROUND_METRICS = (*STAGES, 'total_seconds', 'elapsed_minutes', 'test_accuracy')

NODES = {str(number) for number in range(1, 6)}
HOSTS = {f'fl{number:02d}' for number in range(6)}
EXPECTED_ORDER = [(1, 'high'), (1, 'low-mcs'), (1, 'third'),
                  (2, 'third'), (2, 'low-mcs'), (2, 'high')]


def read_json(path):
    return json.loads(path.read_text())


def verify_client_rounds(path, job, rounds, execution_result):
    for node in job['target_nodes']:
        archive_path = path / f'fl{node:02d}-role-evidence.tar'
        with tarfile.open(archive_path) as archive:
            def read_member(name):
                with archive.extractfile(f'./{name}') as stream:
                    return json.load(stream)

            receipt = read_member('evidence_manifest.json')
            assert (receipt['job_id'], receipt['node_id']) == (job['job_id'], node), archive_path
            allowed_outcomes = {'succeeded'} if execution_result == 'succeeded' else {'succeeded', 'failed', 'aborted'}
            assert receipt['lifecycle_outcome'] in allowed_outcomes, archive_path
            for row in rounds:
                update = row['updates'][str(node)]
                round_id = Path(update['path']).parents[2].name
                prefix = f'rounds/{round_id}'
                model = read_member(f'{prefix}/model.manifest.json')
                sent = read_member(f'{prefix}/update.manifest.json')
                state = read_member(f'{prefix}/round-state.json')
                assert state['state'] == 'succeeded' and state['round_id'] == round_id, archive_path
                assert model['round_id'] == round_id and model['sha256'] == row['input_model_sha256'], archive_path
                assert (sent['round_id'], sent['node_id']) == (round_id, node), archive_path
                assert all(sent[key] == update[key] for key in ('sha256', 'size_bytes')), archive_path


def verify_attempt(path, profile, freeze, expected_rounds):
    job = read_json(path / 'job.json')
    assert job['rounds'] == expected_rounds and job['target_nodes'] == list(range(1, 6)), path
    assert job['model_size_bytes'] == 44_770_302 and job['model_sha256'] == freeze['model_sha256'], path
    status = read_json(path / 'terminal.json')
    recent = status['recent_job']
    assert status['server_state'] == 'IDLE' and status['active_job'] is None, path
    assert recent['recovery_state'] == 'ready', path
    assert all((status['nodes'][node]['readiness'], status['nodes'][node]['reported_state']) == ('READY', 'IDLE')
               for node in NODES), path
    execution_result = recent['execution_result']
    completed = recent['rounds_completed']
    assert recent['job_id'] == job['job_id'] and recent['target_nodes'] == job['target_nodes'], path
    assert execution_result in ('succeeded', 'failed'), path
    assert 0 <= completed <= expected_rounds and (execution_result == 'succeeded') == (completed == expected_rounds), path
    source_rounds = recent['summary']['rounds']
    successful_rounds = [row for row in source_rounds if row['completed']]
    failed_rounds = [row for row in source_rounds if not row['completed']]
    assert len(successful_rounds) == completed and bool(failed_rounds) == (execution_result == 'failed'), path
    assert [row['round_index'] for row in source_rounds] == list(range(1, len(source_rounds) + 1)), path
    for failed in failed_rounds:
        assert set(failed['missing_nodes']) == set(job['target_nodes']) - set(failed['committed_nodes']), path
        assert set(failed['timeline']['t_accept']) == {str(node) for node in failed['committed_nodes']}, path
        assert failed['timeline']['t_eval_done'] is None and failed['timeline']['accuracy'] is None, path
    for key in ('io_timeout_seconds', 'round_timeout_seconds', 'preparation_timeout_seconds'):
        assert recent[key] == freeze[key], (path, key)
    client_data = recent['client_preparation_reports']
    server_data = recent['server_preparation']
    assert set(client_data) == NODES, path
    seed = recent['algorithm']['config']['data_seed']
    for report in (*client_data.values(), server_data):
        assert report['sample_count'] == 10_000 and report['data_seed'] == seed, path
    radio = read_json(path / 'before.json')['radio']
    assert all(radio[key] == value for key, value in freeze['profiles'][profile].items()), path
    assert radio['channel'] == 149 and radio['radio_txpower_dbm'] == 18, path
    assert (radio['fec_k'], radio['fec_n'], radio['guard_interval']) == (8, 12, 'long'), path
    boards = read_json(path / 'boards.json')
    assert {board['host'] for board in boards} == HOSTS, path
    for board in boards:
        expected_mcs = radio['downlink_mcs'] if board['host'] == 'fl00' else radio['uplink_mcs']
        assert board['radio_readback'][4:7] == [0, radio['bandwidth_mhz'], expected_mcs], path
        assert board['fec_readback'][2:] == [8, 12], path
        assert board['nvpmodel'] == 'NV Power Mode: 15W\n0', path
    receiver_path = path / 'job-receivers.json'
    if not receiver_path.exists():
        subprocess.run([sys.executable, '-B', str(Path(__file__).with_name('summarize-receivers.py')),
                        str(path), '--job-archives'], check=True, timeout=60)
    receivers = read_json(receiver_path)['receivers']
    assert set(receivers) == HOSTS, path
    downlinks = sum(row['timeline']['t_dl_done'] is not None for row in source_rounds)
    for host, receipt in receivers.items():
        assert receipt['antenna_samples'] > 0, (path, host)
        if host != 'fl00':
            assert receipt['source'] == f'{host}-role-evidence.tar/role_service.log', (path, host)
            assert receipt['delivered_bytes'] >= downlinks * job['model_size_bytes'], (path, host)
    for host in HOSTS:
        assert (path / f'{host}-native.log').stat().st_size > 0, path
        if host != 'fl00':
            assert (path / f'{host}-role-evidence.tar').stat().st_size > 0, path
    rounds = read_json(path / 'rounds.json')
    assert [row['round'] for row in rounds] == list(range(1, completed + 1)), path
    verify_client_rounds(path, job, successful_rounds, execution_result)
    first_pub = source_rounds[0]['timeline']['t_pub']
    previous_eval = None
    previous_model = freeze['model_sha256']
    for row, source in zip(rounds, successful_rounds, strict=True):
        timeline = row['timeline']
        assert source['completed'] and source['round_index'] == row['round'], path
        assert source['timeline'] == timeline and source['committed_nodes'] == job['target_nodes'], path
        assert set(source['updates']) == NODES and source['input_model_sha256'] == previous_model, path
        previous_model = source['output_model_sha256']
        accepted = timeline['t_accept']
        assert set(accepted) == NODES and set(row['training']) == NODES, path
        assert all(timeline['t_dl_done'] <= value <= timeline['all_max'] for value in accepted.values()), path
        assert timeline['all_max'] == max(accepted.values()), path
        assert previous_eval is None or previous_eval <= timeline['t_pub'], path
        pub, down, all_at, evaluated = (timeline[key] for key in ('t_pub', 't_dl_done', 'all_max', 't_eval_done'))
        assert math.isclose(row['total_seconds'], evaluated - pub), path
        assert math.isclose(row['model_downlink_seconds'], down - pub), path
        assert math.isclose(row['uplink_all_seconds'], all_at - down - row['local_training_seconds']), path
        assert math.isclose(row['aggregation_evaluation_seconds'], evaluated - all_at), path
        assert row['test_accuracy'] == timeline['accuracy'] == source['metrics']['accuracy'], path
        assert math.isclose(row['elapsed_minutes'], (timeline['t_eval_done'] - first_pub) / 60), path
        assert row['training'] == {str(fact['node_id']): fact for fact in source['training']}, path
        for fact in row['training'].values():
            assert fact['sample_count'] == 10_000 and fact['device']['type'] == 'cuda', path
            assert fact['round_index'] == row['round'] and fact['base_model_sha256'] == source['input_model_sha256'], path
            assert fact['training_started_at_ms'] < fact['training_finished_at_ms'], path
        assert math.isclose(row['local_training_seconds'], median(
            fact['training_duration_seconds'] for fact in row['training'].values())), path
        previous_eval = timeline['t_eval_done']
    return dict(job_id=job['job_id'], profile=profile, rounds=completed, planned_rounds=expected_rounds,
                execution_result=execution_result, reason=recent['reason'], error=recent.get('error'),
                failed_rounds=[dict(round=row['round_index'], missing_nodes=row['missing_nodes'])
                               for row in failed_rounds],
                started_at=recent['started_at'], completed_at=recent['summary']['completed_at'],
                data_seed=seed, data_sha256={
                    'train': {node: report['data_sha256'] for node, report in client_data.items()},
                    'test': server_data['data_sha256'],
                }, initial_accuracy=recent['summary']['initial_metrics']['accuracy'],
                final_accuracy=rounds[-1]['test_accuracy'] if rounds else None,
                final_elapsed_minutes=rounds[-1]['elapsed_minutes'] if rounds else None)


def verify_tables(root, manifest):
    def read_csv(name):
        with (root / name).open(newline='') as stream:
            return list(csv.DictReader(stream))

    attempts = {row['job_id']: row for row in read_csv('attempts.csv')}
    rounds = read_csv('rounds.csv')
    assert set(attempts) == {row['job_id'] for row in manifest}
    assert len(rounds) == sum(row['rounds'] for row in manifest)
    for row in manifest:
        attempt = attempts[row['job_id']]
        assert attempt['status'] == row['execution_result']
        assert int(attempt['completed_rounds']) == row['rounds']
        exported = [entry for entry in rounds if entry['job_id'] == row['job_id']]
        source = read_json(root / row['job_id'] / 'rounds.json')
        assert len(exported) == len(source) == row['rounds'], row['job_id']
        for entry, expected in zip(exported, source, strict=True):
            assert entry['profile'] == row['profile'] and int(entry['round']) == expected['round'], entry
            assert all(float(entry[key]) == expected[key] for key in ROUND_METRICS), entry
    failed = {(row['job_id'], row['round_index']): row['missing_nodes']
              for row in read_json(root / 'failed-rounds.json')}
    assert failed == {(job['job_id'], row['round']): row['missing_nodes']
                      for job in manifest for row in job['failed_rounds']}
    profiles = {row['profile'] for row in manifest}
    figure4 = {row['profile']: row for row in read_csv('figure4.csv')}
    figure5 = read_csv('figure5.csv')
    paired = []
    for profile in sorted(profiles):
        successes = {row['job_id']: row for row in manifest
                     if row['profile'] == profile and row['execution_result'] == 'succeeded'}
        profile_rounds = [row for row in rounds if row['profile'] == profile]
        if profile_rounds:
            bars = figure4[profile]
            medians = {key: median(float(row[key]) for row in profile_rounds) for key in (*STAGES, 'total_seconds')}
            assert int(bars['contributing_rounds']) == len(profile_rounds), profile
            assert all(float(bars[key]) == medians[key] for key in STAGES), profile
            assert float(bars['stacked_seconds']) == sum(medians[key] for key in STAGES), profile
            assert float(bars['observed_total_median_seconds']) == medians['total_seconds'], profile
        else:
            assert profile not in figure4, profile
        points = [row for row in figure5 if row['profile'] == profile]
        assert [int(row['round']) for row in points] == (list(range(9)) if len(successes) == 2 else []), profile
        if len(successes) == 2:
            paired.append(profile)
            assert float(points[0]['elapsed_minutes']) == 0, profile
            assert float(points[0]['test_accuracy']) == mean(row['initial_accuracy'] for row in successes.values()), profile
            for index, point in enumerate(points[1:], 1):
                same_round = [row for row in profile_rounds if row['job_id'] in successes and int(row['round']) == index]
                assert len(same_round) == 2, (profile, index)
                for key in ('elapsed_minutes', 'test_accuracy'):
                    assert float(point[key]) == mean(float(row[key]) for row in same_round), (profile, index, key)
    return paired


def main(batch):
    root = batch / 'formal'
    freeze = read_json(batch / 'freeze.json')
    manifest = [verify_attempt(root / f'weft-five-formal-b{block}-{profile}', profile, freeze, 8)
                for block, profile in EXPECTED_ORDER]
    for previous, current in zip(manifest, manifest[1:]):
        assert previous['started_at'] < previous['completed_at'] <= current['started_at'], current['job_id']
        for field in ('data_seed', 'data_sha256', 'initial_accuracy'):
            assert previous[field] == current[field], (current['job_id'], field)
    paired_profiles = verify_tables(root, manifest)
    with (root / 'delivery-verification.json').open('x') as stream:
        json.dump(dict(verified_attempts=len(manifest), planned_rounds=sum(row['planned_rounds'] for row in manifest),
                       complete_attempts=sum(row['execution_result'] == 'succeeded' for row in manifest),
                       verified_rounds=sum(row['rounds'] for row in manifest),
                       figure5_paired_profiles=paired_profiles,
                       inter_block_gap_seconds=manifest[3]['started_at'] - manifest[2]['completed_at'],
                       attempts=manifest),
                  stream, ensure_ascii=False, indent=2)
        stream.write('\n')


if __name__ == '__main__':
    main(Path(sys.argv[1]))
