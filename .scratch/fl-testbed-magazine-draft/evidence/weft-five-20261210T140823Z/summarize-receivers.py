#!/usr/bin/env python3
"""按接收进程汇总原生统计。"""
import hashlib
import io
import json
from pathlib import Path
import sys
import tarfile


def summarize(stream, expected_mcs, expected_bandwidth):
    antenna_samples = matched_samples = rssi_sum = 0
    received = known_data = recovered = lost = intervals = delivered_bytes = 0
    sources = {}
    for line in stream:
        fields = line.rstrip('\n').split('\t')
        if len(fields) < 3 or not fields[0].isdigit():
            continue
        if fields[1] == 'RX_ANT' and len(fields) == 5:
            frequency, mcs, bandwidth = map(int, fields[2].split(':'))
            samples, _, rssi, *_ = map(int, fields[4].split(':'))
            antenna_samples += samples
            rssi_sum += samples * rssi
            if (frequency, mcs, bandwidth) == (5745, expected_mcs, expected_bandwidth):
                matched_samples += samples
        elif fields[1] == 'PKT':
            raw, _, _, _, data, _, fec, missing, _, _, outgoing = map(int, fields[2].split(':'))
            received += raw
            known_data += data
            recovered += fec
            lost += missing
            delivered_bytes += outgoing
            intervals += 1
        elif fields[1] == 'PKT_SRC':
            node, raw, _, fec, missing, output, _ = map(int, fields[2].split(':'))
            counts = sources.setdefault(str(node), dict(raw_packets=0, fec_recovered=0,
                                                        unrecovered_gaps=0, delivered_packets=0))
            counts['raw_packets'] += raw
            counts['fec_recovered'] += fec
            counts['unrecovered_gaps'] += missing
            counts['delivered_packets'] += output
    return dict(antenna_samples=antenna_samples, expected_phy_antenna_samples=matched_samples,
                expected_phy_share=matched_samples / antenna_samples if antenna_samples else None,
                approximate_average_rssi_dbm=rssi_sum / antenna_samples if antenna_samples else None,
                raw_packets=received, recognized_data_packets=known_data, fec_recovered=recovered,
                unrecovered_gaps=lost, delivered_bytes=delivered_bytes, intervals=intervals,
                wfb_source_counts=sources)


def summarize_client(root, host, mcs, bandwidth):
    path = root / f'{host}-role-evidence.tar'
    with tarfile.open(path) as archive:
        with archive.extractfile('./evidence_manifest.json') as stream:
            manifest = json.load(stream)
        with archive.extractfile('./role_service.log') as stream:
            raw = stream.read()
    receipt = manifest['files']['role_service.log']
    assert manifest['job_id'] == root.name and manifest['node_id'] == int(host[2:]), path
    assert (len(raw), hashlib.sha256(raw).hexdigest()) == (receipt['size_bytes'], receipt['sha256']), path
    with io.TextIOWrapper(io.BytesIO(raw), encoding='utf-8', errors='replace') as stream:
        counts = summarize(stream, mcs, bandwidth)
    return dict(source=f'{path.name}/role_service.log', source_sha256=receipt['sha256'], **counts)


def main(path, job_archives=False):
    root = Path(path)
    before = json.loads((root / 'before.json').read_text())['radio']
    bandwidth = before['bandwidth_mhz']
    results = {}
    for host in ('fl00', 'fl01', 'fl02', 'fl03', 'fl04', 'fl05'):
        mcs = before['uplink_mcs'] if host == 'fl00' else before['downlink_mcs']
        if job_archives and host != 'fl00':
            results[host] = summarize_client(root, host, mcs, bandwidth)
        else:
            log = root / f'{host}-native.log'
            with log.open(errors='replace') as stream:
                results[host] = dict(source=log.name, **summarize(stream, mcs, bandwidth))
    filename = 'job-receivers.json' if job_archives else 'receivers.json'
    with (root / filename).open('x') as stream:
        json.dump(dict(
            sample_unit='RX_ANT 天线接收样本，同一帧可能被双天线分别计数',
            rssi='原生日志区间 RSSI 整数均值按样本数加权',
            interval=('服务端常驻链路日志与客户端作业进程的日志，包含控制帧和空档'
                      if job_archives else '节点常驻链路日志，限链路状态排查'),
            guard_interval='启动档位和 GET_RADIO 读回单列',
            receivers=results), stream, ensure_ascii=False, indent=2)
        stream.write('\n')


if __name__ == '__main__':
    main(sys.argv[1], job_archives=sys.argv[2:] == ['--job-archives'])
