#!/usr/bin/env python3
"""使用 WFB TUN 逐端验证上下行 UDP 小包和 TCP 载荷。"""
import json
import os
from pathlib import Path
import secrets
import select
import socket
import subprocess
import sys
import time
import urllib.request

SSH = ('ssh', '-oBatchMode=yes', '-oConnectTimeout=4', '-oStrictHostKeyChecking=yes',
       '-oControlMaster=no', '-oControlPath=none')
PACKETS = 12
SIZE = 1024
STATUS_URL = 'http://127.0.0.1:9090/api/v1/status'
WORKER = r'''
import hashlib, json, socket, sys, time
mode, local_ip, tun, peer_ip, nonce, count, size, port = sys.argv[1:]
count, size, port = int(count), int(size), int(port)

def payload(seq):
    return hashlib.shake_256(f'{nonce}/{seq}'.encode()).digest(size)

with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, tun.encode() + b'\0')
    sock.bind((local_ip, port if mode == 'recv' else 0))
    if mode == 'send':
        for seq in range(count):
            assert sock.sendto(payload(seq), (peer_ip, port)) == size
            if seq + 1 < count:
                time.sleep(0.08)
        print(json.dumps({'sent':count, 'bytes':count * size, 'tun':tun}), flush=True)
    else:
        print(json.dumps({'listening':sock.getsockname(), 'tun':tun}), flush=True)
        expected = {payload(seq):seq for seq in range(count)}
        received = set()
        wrong = duplicates = 0
        deadline = time.monotonic() + 5
        while len(received) < count:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            sock.settimeout(remaining)
            try:
                data, source = sock.recvfrom(65535)
            except socket.timeout:
                break
            if source[0] != peer_ip or data not in expected:
                wrong += 1
                continue
            seq = expected[data]
            duplicates += seq in received
            received.add(seq)
        print(json.dumps({'received':len(received), 'bytes':len(received) * size,
                          'missing':sorted(set(range(count)) - received), 'wrong':wrong,
                          'duplicates':duplicates, 'tun':tun}), flush=True)
'''
TCP_WORKER = r'''
import hashlib, json, socket, sys
mode, local_ip, tun, peer_ip, nonce, _count, _size, port = sys.argv[1:]
port = int(port)
payload = hashlib.shake_256(nonce.encode()).digest(64 * 1024)
expected = hashlib.sha256(payload).hexdigest()
with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
    sock.settimeout(7)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, tun.encode() + b'\0')
    sock.bind((local_ip, port if mode == 'recv' else 0))
    if mode == 'send':
        sock.connect((peer_ip, port))
        sock.sendall(payload)
        sock.shutdown(socket.SHUT_WR)
        print(json.dumps({'sent': len(payload), 'sha256': expected, 'tun': tun}), flush=True)
    else:
        sock.listen(1)
        print(json.dumps({'listening': sock.getsockname(), 'tun': tun}), flush=True)
        conn, source = sock.accept()
        with conn:
            assert source[0] == peer_ip, source
            conn.settimeout(7)
            digest = hashlib.sha256()
            size = 0
            while size <= len(payload):
                chunk = conn.recv(8192)
                if not chunk:
                    break
                size += len(chunk)
                digest.update(chunk)
        actual = digest.hexdigest()
        print(json.dumps({'received': size, 'sha256': actual, 'tun': tun,
                          'matched': size == len(payload) and actual == expected}), flush=True)
'''


def check_status(path: Path):
    with urllib.request.urlopen(STATUS_URL, timeout=4) as reply:
        status = json.load(reply)
    path.write_text(json.dumps(status, ensure_ascii=False, indent=2) + '\n')
    assert status['server_state'] == 'IDLE' and status['active_job'] is None
    assert status['link_process']['running'] and status['tun']['is_active']
    for i in range(1, 6):
        node = status['nodes'][str(i)]
        assert (node['node_id'], node['tun_ip'], node['readiness'], node['reported_state'],
                node['current_channel']) == (i, f'10.80.0.{10 + i}', 'READY', 'IDLE', 149), node
        assert node['last_heartbeat_ago_seconds'] < 8, node
    return status


def endpoint(i):
    return ('fl00', '10.80.0.1', 'fl-s') if i == 0 else (f'fl{i:02}', f'10.80.0.{10 + i}', f'fl-c{i}')


def worker_command(endpoint, mode, peer, nonce, port):
    host, address, tun = endpoint
    command = ('sudo', '-n', 'python3', '-u', '-', mode, address, tun, peer[1], nonce,
               str(PACKETS), str(SIZE), str(port))
    return command if host == 'fl00' else (*SSH, host, *command)


def smoke(sender, receiver, tcp):
    nonce = secrets.token_hex(12)
    worker = TCP_WORKER if tcp else WORKER
    with subprocess.Popen(worker_command(receiver, 'recv', sender, nonce, 0), stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE) as receive:
        try:
            receive.stdin.write(worker.encode())
            receive.stdin.close()
            receive.stdin = None
            # 使用文件描述符读取就绪行，避免文本层预读吞掉后续结果。
            deadline = time.monotonic() + 5
            ready_line = bytearray()
            while not ready_line.endswith(b'\n'):
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not select.select([receive.stdout], [], [], remaining)[0]:
                    raise TimeoutError(f'{receiver[0]} 的接收进程未就绪')
                byte = os.read(receive.stdout.fileno(), 1)
                if not byte:
                    raise RuntimeError(receive.stderr.read().decode())
                ready_line.extend(byte)
            ready = json.loads(ready_line)
            assert ready['listening'][0] == receiver[1] and ready['tun'] == receiver[2], ready
            send = subprocess.run(worker_command(sender, 'send', receiver, nonce, ready['listening'][1]),
                                  input=worker, capture_output=True, text=True, check=True, timeout=9)
            stdout, stderr = receive.communicate(timeout=9)
            if receive.returncode:
                raise RuntimeError(stderr.decode())
            arrival = json.loads(stdout)
            sent = json.loads(send.stdout)
            if tcp:
                passed = (arrival['matched'] and sent['sent'] == arrival['received'] == 64 * 1024
                          and sent['sha256'] == arrival['sha256'])
            else:
                passed = sent['sent'] == arrival['received'] == PACKETS and arrival['wrong'] == 0
            return {'from': sender[0], 'to': receiver[0], 'sent': sent, 'arrival': arrival,
                    'passed': passed}
        finally:
            if receive.poll() is None:
                receive.kill()


def main():
    output = Path(__file__).resolve().parent
    tcp = sys.argv[1:] == ['tcp']
    label = 'tcp' if tcp else 'smoke'
    check_status(output / f'status-at-{label}-start.json')
    results = []
    for i in range(1, 6):
        for direction, first, second in (('down', 0, i), ('up', i, 0)):
            try:
                result = smoke(endpoint(first), endpoint(second), tcp)
            except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
                result = {'from': endpoint(first)[0], 'to': endpoint(second)[0], 'passed': False,
                          'error': str(exc), 'stderr': getattr(exc, 'stderr', None)}
            result['direction'] = direction
            results.append(result)
            print(json.dumps(result, ensure_ascii=False), flush=True)
    check_status(output / ('status-after-tcp.json' if tcp else 'status-after.json'))
    return 0 if all(row['passed'] for row in results) else 1


if __name__ == '__main__':
    sys.exit(main())
