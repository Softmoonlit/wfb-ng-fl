#!/usr/bin/env python3
"""六次等量闭环完成后写出实测记录和单轮资格试验参数。"""
import hashlib
import json
from pathlib import Path

BATCH = Path(__file__).resolve().parent
EXPECTED = {"high": (40, 4, 5, 18000), "low-mcs": (40, 3, 4, 18000),
            "ht20": (20, 4, 5, 8000)}
FIELDS = ('bandwidth_mhz', 'downlink_mcs', 'uplink_mcs', 'uftp_rate_kbps')


def elapsed(rows, phase):
    selected = [row for row in rows if row['phase']==phase]
    assert selected[0]['event']=='dispatch_start' and len(selected)==7
    assert all(event['ok'] for event in selected[1:])
    return selected[-1]['monotonic'] - selected[0]['monotonic']


def main():
    records, profiles = {}, {}
    expected_payload = BATCH.parents[1] / 'models/cifar10-resnet18-seed7.pt'
    digest = hashlib.sha256(expected_payload.read_bytes()).hexdigest()
    for profile, values in EXPECTED.items():
        profiles['third' if profile=='ht20' else profile] = dict(zip(FIELDS,values))
        records[profile] = []
        for repeat in (1, 2):
            run = f'weft05-20261210T140823Z-{profile}-r{repeat}'
            log = BATCH/'runs'/run/'progress.jsonl'
            rows = list(map(json.loads,log.read_text().splitlines()))
            plan, final = rows[0]['result'],rows[-1]
            assert plan['nodes']==[1,2,3,4,5] and plan['bytes']==44_770_302
            assert plan['payload']['sha256']==digest
            assert {field:plan['radio_patch'][field] for field in FIELDS} == dict(zip(FIELDS,values))
            assert final['phase']=='result'
            assert all(final[key] is True for key in ('transfer_verified','cleanup_ok','restore_ok'))
            records[profile].append(dict(run=run, evidence=str(log),
                                         downlink_seconds=elapsed(rows,'publish'),
                                         uplink_seconds=elapsed(rows,'submit')))
    seed = dict(model_sha256=digest, profiles=profiles, pretests=records,
                stage='one-round-qualification', io_timeout_seconds=600,
                round_timeout_seconds=1500, preparation_timeout_seconds=300)
    with (BATCH/'freeze.json').open('x') as stream:
        json.dump(seed, stream, ensure_ascii=False, indent=2)
        stream.write('\n')


if __name__=='__main__':
    main()
