#!/usr/bin/env python3
"""Bounded, passive WFB-NG Radiotap telemetry for WEFT issue 08 evidence.

This module deliberately lives outside the runtime.  ``capture`` only starts
an already-installed tcpdump on an existing monitor interface; it does not
create or reconfigure an interface, inject frames, or start a WFB service.
``summarize`` is an offline parser for classic libpcap files (DLT 127).
"""

from __future__ import annotations

import argparse
import collections
import json
import os
from pathlib import Path
import re
import signal
import struct
import subprocess
import sys
import time
from typing import BinaryIO, Dict, Iterable, Iterator, List, Optional, Tuple


DLT_IEEE802_11_RADIO = 127
RADIOTAP_F_FCS = 0x10
RADIOTAP_F_BADFCS = 0x40
RADIOTAP_MCS_HAVE_BW = 0x01
RADIOTAP_MCS_HAVE_MCS = 0x02
RADIOTAP_MCS_HAVE_GI = 0x04
RADIOTAP_MCS_SGI = 0x04
RADIOTAP_VHT_KNOWN_GI = 0x0004
RADIOTAP_VHT_KNOWN_BW = 0x0040
RADIOTAP_VHT_FLAG_SGI = 0x04

# A monitor capture needs the Radiotap header, 24-byte 802.11 header, and the
# first 20 bytes of the WFB data header.  256 is enough and keeps disk/I/O
# bounded even when tcpdump is given a very large WFB payload.
DEFAULT_SNAPLEN = 256
MAX_SNAPLEN = 2048
DEFAULT_MAX_FRAMES = 4000
MAX_MAX_FRAMES = 10000
DEFAULT_DURATION = 20
MAX_DURATION = 600
DEFAULT_MAX_RECORDS = 20000

# index: (alignment, size), for the standard Radiotap namespace.  Unknown
# namespaces are rejected rather than guessed, preventing false PHY readings.
RADIOTAP_FIELDS = {
    0: (8, 8),    # TSFT
    1: (1, 1),    # FLAGS
    2: (1, 1),    # RATE
    3: (2, 4),    # CHANNEL
    4: (2, 2),    # FHSS
    5: (1, 1),    # DBM_ANTSIGNAL
    6: (1, 1),    # DBM_ANTNOISE
    7: (2, 2),    # LOCK_QUALITY
    8: (2, 2),    # TX_ATTENUATION
    9: (2, 2),    # DB_TX_ATTENUATION
    10: (1, 1),   # DBM_TX_POWER
    11: (1, 1),   # ANTENNA
    12: (1, 1),   # DB_ANTSIGNAL
    13: (1, 1),   # DB_ANTNOISE
    14: (2, 2),   # RX_FLAGS
    15: (2, 2),   # TX_FLAGS
    16: (1, 1),   # RTS_RETRIES
    17: (1, 1),   # DATA_RETRIES
    19: (1, 3),   # MCS
    20: (4, 8),   # AMPDU_STATUS
    21: (2, 12),  # VHT
    22: (8, 12),  # TIMESTAMP
}


class TelemetryError(ValueError):
    """Malformed or unsupported capture input."""


def _align(value: int, alignment: int) -> int:
    return (value + alignment - 1) & ~(alignment - 1)


def _u16(data: bytes) -> int:
    return struct.unpack_from("<H", data)[0]


def _u32(data: bytes) -> int:
    return struct.unpack_from("<I", data)[0]


def _u64(data: bytes) -> int:
    return struct.unpack_from("<Q", data)[0]


def parse_radiotap(packet: bytes) -> Dict[str, object]:
    """Decode the standard Radiotap fields needed by issue 08.

    The return value contains only bounded scalar/list fields.  RSSI/noise
    lists are limited by the number of Radiotap arguments in one frame.
    """
    if len(packet) < 8:
        raise TelemetryError("short radiotap header")
    if packet[0] != 0:
        raise TelemetryError("unsupported radiotap version")
    rtap_len = _u16(packet[2:4])
    if rtap_len < 8 or rtap_len > len(packet):
        raise TelemetryError("invalid radiotap length")

    present_words: List[int] = []
    cursor = 4
    while True:
        if cursor + 4 > rtap_len:
            raise TelemetryError("truncated radiotap present bitmap")
        word = _u32(packet[cursor:cursor + 4])
        present_words.append(word)
        cursor += 4
        if not (word & (1 << 31)):
            break
        if len(present_words) > 8:
            raise TelemetryError("too many radiotap present words")

    fields: Dict[int, bytes] = {}
    offset = cursor
    for word_index, word in enumerate(present_words):
        for bit in range(31):
            if not (word & (1 << bit)):
                continue
            index = word_index * 32 + bit
            spec = RADIOTAP_FIELDS.get(index)
            if spec is None:
                raise TelemetryError("unsupported radiotap field %d" % index)
            alignment, size = spec
            offset = _align(offset, alignment)
            if offset + size > rtap_len:
                raise TelemetryError("truncated radiotap field %d" % index)
            fields[index] = packet[offset:offset + size]
            offset += size
    if offset > rtap_len:
        raise TelemetryError("radiotap fields exceed header")

    result: Dict[str, object] = {
        "length": rtap_len,
        "flags": fields.get(1, b"\x00")[0],
        "rssi_dbm": [],
        "noise_dbm": [],
        "antenna": [],
        "mcs": None,
        "bandwidth_mhz": None,
        "guard_interval": "unknown",
        "self_injected": 15 in fields,
    }
    if 3 in fields:
        result["frequency_mhz"] = _u16(fields[3][:2])
    else:
        result["frequency_mhz"] = None
    if 5 in fields:
        result["rssi_dbm"] = [struct.unpack("b", fields[5][:1])[0]]
    if 6 in fields:
        result["noise_dbm"] = [struct.unpack("b", fields[6][:1])[0]]
    if 11 in fields:
        result["antenna"] = [fields[11][0]]

    if 19 in fields:
        mcs_known, mcs_flags, mcs_index = fields[19]
        if mcs_known & RADIOTAP_MCS_HAVE_MCS:
            result["mcs"] = mcs_index & 0x7F
        if mcs_known & RADIOTAP_MCS_HAVE_BW:
            result["bandwidth_mhz"] = {
                0: 20, 1: 40, 2: 20, 3: 20,
            }.get(mcs_flags & 0x03)
        if mcs_known & RADIOTAP_MCS_HAVE_GI:
            result["guard_interval"] = "short" if (mcs_flags & RADIOTAP_MCS_SGI) else "long"
        result["phy_mode"] = "HT"

    if 21 in fields:
        vht = fields[21]
        known = _u16(vht[:2])
        vht_flags = vht[2]
        vht_bandwidth = vht[3]
        mcs_nss = vht[4]
        # A VHT radiotap bandwidth is encoded as 0=20, 1..3=40, 4..10=80,
        # 11=160; preserve the useful channel width rather than raw coding.
        if known & RADIOTAP_VHT_KNOWN_BW:
            if vht_bandwidth == 0:
                result["bandwidth_mhz"] = 20
            elif 1 <= vht_bandwidth <= 3:
                result["bandwidth_mhz"] = 40
            elif 4 <= vht_bandwidth <= 10:
                result["bandwidth_mhz"] = 80
            elif vht_bandwidth == 11:
                result["bandwidth_mhz"] = 160
        if known & RADIOTAP_VHT_KNOWN_GI:
            result["guard_interval"] = "short" if (vht_flags & RADIOTAP_VHT_FLAG_SGI) else "long"
        result["mcs"] = (mcs_nss >> 4) & 0x0F
        result["phy_mode"] = "VHT"

    return result


def _empty_phy() -> Dict[str, object]:
    return {
        "frames": 0,
        "mcs": {},
        "bandwidth_mhz": {},
        "guard_interval": {},
        "frequency_mhz": {},
        "rssi_dbm": {"samples": 0, "min": None, "mean": None, "max": None},
        "noise_dbm": {"samples": 0, "min": None, "mean": None, "max": None},
        "antennas": {},
        "_rssi_sum": 0,
        "_noise_sum": 0,
    }


def _add_count(mapping: Dict[str, int], value: object) -> None:
    key = str(value) if value is not None else "unknown"
    mapping[key] = mapping.get(key, 0) + 1


def _add_phy(target: Dict[str, object], radio: Dict[str, object]) -> None:
    target["frames"] = int(target["frames"]) + 1
    _add_count(target["mcs"], radio.get("mcs"))
    _add_count(target["bandwidth_mhz"], radio.get("bandwidth_mhz"))
    _add_count(target["guard_interval"], radio.get("guard_interval"))
    _add_count(target["frequency_mhz"], radio.get("frequency_mhz"))
    for antenna in radio.get("antenna", []):
        _add_count(target["antennas"], antenna)
    for field_name, sum_name in (("rssi_dbm", "_rssi_sum"), ("noise_dbm", "_noise_sum")):
        values = radio.get(field_name, [])
        if not isinstance(values, list):
            continue
        stats = target[field_name]
        for value in values:
            value = int(value)
            stats["samples"] += 1
            stats["min"] = value if stats["min"] is None else min(stats["min"], value)
            stats["max"] = value if stats["max"] is None else max(stats["max"], value)
            target[sum_name] = int(target[sum_name]) + value


def _finish_phy(target: Dict[str, object]) -> None:
    for field_name, sum_name in (("rssi_dbm", "_rssi_sum"), ("noise_dbm", "_noise_sum")):
        stats = target[field_name]
        if stats["samples"]:
            stats["mean"] = round(target[sum_name] / stats["samples"], 2)
        del target[sum_name]


def _new_source() -> Dict[str, object]:
    return {
        "frames": 0,
        "data_frames": 0,
        "session_ids": set(),
        "blocks": {},
        "duplicate_fragments": 0,
        "phy": _empty_phy(),
    }


def _wfb_frame(frame: bytes, channel_id: int) -> Tuple[str, Optional[int], Optional[Tuple[int, int, int, int]]]:
    """Return (kind, source_node, data identity) for a WFB 802.11 frame."""
    if len(frame) < 24:
        return "short_80211", None, None
    # WFB addresses are W:B:<big-endian channel_id>; both source and BSSID
    # are checked so unrelated traffic with only a matching prefix is ignored.
    if frame[10:12] != b"WB" or frame[16:18] != b"WB":
        return "not_wfb", None, None
    if int.from_bytes(frame[12:16], "big") != channel_id or int.from_bytes(frame[18:22], "big") != channel_id:
        return "wrong_channel", None, None
    payload = frame[24:]
    if not payload:
        return "empty_wfb", None, None
    packet_type = payload[0]
    if packet_type == 1:
        if len(payload) < 20 or payload[1:3] != b"WB" or payload[3] != 1:
            return "invalid_data_header", None, None
        session_id = int.from_bytes(payload[4:12], "big")
        nonce = int.from_bytes(payload[12:20], "big")
        source = (nonce >> 56) & 0xFF
        block = (nonce >> 8) & ((1 << 48) - 1)
        fragment = nonce & 0xFF
        if source == 0:
            return "invalid_source", None, None
        return "data", source, (session_id, block, fragment, nonce)
    if packet_type == 2:
        return "session", None, None
    if packet_type == 3:
        # control envelope: packet_type, magic(2), version, control_type,
        # source_node, target_node, ...
        if len(payload) < 8 or payload[1:3] != b"TK" or payload[3] != 2:
            return "invalid_control_header", None, None
        source = payload[5]
        return "control", source if source else None, None
    return "unknown_wfb_type", None, None


def _pcap_header(stream: BinaryIO) -> Tuple[str, int, int]:
    raw = stream.read(24)
    if len(raw) != 24:
        raise TelemetryError("short pcap global header")
    magic = raw[:4]
    if magic in (b"\xd4\xc3\xb2\xa1", b"\x4d\x3c\xb2\xa1"):
        endian = "<"
    elif magic in (b"\xa1\xb2\xc3\xd4", b"\xa1\xb2\x3c\x4d"):
        endian = ">"
    else:
        raise TelemetryError("not a classic pcap file")
    _, major, minor, _zone, _sigfigs, snaplen, linktype = struct.unpack(endian + "IHHIIII", raw)
    if linktype != DLT_IEEE802_11_RADIO:
        raise TelemetryError("pcap link type %d is not Radiotap" % linktype)
    if snaplen == 0 or snaplen > 16 * 1024 * 1024:
        raise TelemetryError("invalid pcap snaplen")
    return endian, snaplen, linktype


def _iter_pcap(path: Path, max_records: int) -> Iterator[bytes]:
    with path.open("rb") as stream:
        endian, snaplen, _ = _pcap_header(stream)
        for record_index in range(max_records):
            header = stream.read(16)
            if not header:
                return
            if len(header) != 16:
                raise TelemetryError("truncated pcap record header")
            _sec, _usec, incl_len, _orig_len = struct.unpack(endian + "IIII", header)
            if incl_len > 1024 * 1024:
                # Never allocate based on an untrusted capture length.
                remaining = incl_len
                while remaining:
                    chunk = stream.read(min(remaining, 65536))
                    if not chunk:
                        raise TelemetryError("truncated oversized pcap record")
                    remaining -= len(chunk)
                continue
            data = stream.read(incl_len)
            if len(data) != incl_len:
                raise TelemetryError("truncated pcap record")
            if incl_len > snaplen:
                raise TelemetryError("pcap record exceeds declared snaplen")
            yield data
        # The explicit cap is intentional: it bounds CPU/memory for an
        # accidentally reused or unbounded capture file.


def summarize_pcap(path: Path, receiver: str, channel_id: int,
                   fec_k: Optional[int] = None, fec_n: Optional[int] = None,
                   max_records: int = DEFAULT_MAX_RECORDS) -> Dict[str, object]:
    if not receiver or any(ch.isspace() for ch in receiver):
        raise TelemetryError("receiver must be a non-empty label without whitespace")
    if not 0 <= channel_id <= 0xFFFFFFFF:
        raise TelemetryError("channel_id must fit uint32")
    if max_records < 1 or max_records > 1_000_000:
        raise TelemetryError("max_records outside safe bound")
    if fec_k is not None and (fec_k < 1 or fec_k > 255):
        raise TelemetryError("fec_k must be 1..255")
    if fec_n is not None and (fec_n < 1 or fec_n > 255):
        raise TelemetryError("fec_n must be 1..255")
    if fec_k is not None and fec_n is not None and fec_k > fec_n:
        raise TelemetryError("fec_k must not exceed fec_n")

    counts = collections.Counter()
    overall_phy = _empty_phy()
    sources: Dict[int, Dict[str, object]] = {}
    records = 0
    for packet in _iter_pcap(path, max_records):
        records += 1
        try:
            radio = parse_radiotap(packet)
        except TelemetryError:
            counts["radiotap_parse_errors"] += 1
            continue
        flags = int(radio["flags"])
        if radio["self_injected"]:
            counts["self_injected"] += 1
            continue
        if flags & RADIOTAP_F_BADFCS:
            counts["bad_fcs"] += 1
            continue
        rtap_len = int(radio["length"])
        if rtap_len + 24 > len(packet):
            counts["short_80211"] += 1
            continue
        kind, source, identity = _wfb_frame(packet[rtap_len:], channel_id)
        if kind in ("not_wfb", "wrong_channel"):
            counts["outside_wfb_stream"] += 1
            continue
        counts["wfb_frames"] += 1
        _add_phy(overall_phy, radio)
        counts[kind] += 1
        if source is None:
            continue
        source_stats = sources.setdefault(source, _new_source())
        source_stats["frames"] += 1
        _add_phy(source_stats["phy"], radio)
        if kind == "data" and identity is not None:
            session_id, block, fragment, _nonce = identity
            source_stats["data_frames"] += 1
            source_stats["session_ids"].add(session_id)
            block_key = (session_id, block)
            fragments = source_stats["blocks"].setdefault(block_key, set())
            if fragment in fragments:
                source_stats["duplicate_fragments"] += 1
            fragments.add(fragment)

    summary_sources: Dict[str, object] = {}
    for source, source_stats in sorted(sources.items()):
        blocks = source_stats["blocks"]
        observed_fragments = sum(len(items) for items in blocks.values())
        block_count = len(blocks)
        source_result: Dict[str, object] = {
            "frames": source_stats["frames"],
            "data_frames": source_stats["data_frames"],
            "session_count": len(source_stats["session_ids"]),
            "unique_blocks": block_count,
            "unique_fragments": observed_fragments,
            "duplicate_fragments": source_stats["duplicate_fragments"],
            "phy": source_stats["phy"],
            "attribution": "WFB data_nonce source_node",
        }
        if fec_n is not None and block_count:
            expected = block_count * fec_n
            source_result["fragment_coverage"] = {
                "fec_k": fec_k,
                "fec_n": fec_n,
                "observed_unique_fragments": observed_fragments,
                "expected_slots_for_observed_blocks": expected,
                "coverage_pct": round(100.0 * observed_fragments / expected, 2),
                "potential_missing_fragment_slots": expected - observed_fragments,
                "caveat": "capture-window lower bound; this is not transmitter loss without sent-frame totals",
            }
            if fec_k is not None:
                decodable = sum(1 for items in blocks.values() if len(items) >= fec_k)
                source_result["fec_threshold"] = {
                    "blocks_at_or_above_k": decodable,
                    "blocks_below_k": block_count - decodable,
                    "coverage_pct": round(100.0 * decodable / block_count, 2),
                }
        _finish_phy(source_stats["phy"])
        source_result["phy"] = source_stats["phy"]
        summary_sources[str(source)] = source_result

    _finish_phy(overall_phy)
    for key in ("data", "session", "control", "unknown_wfb_type", "invalid_data_header", "invalid_control_header", "invalid_source"):
        counts.setdefault(key, 0)
    counts["records_read"] = records
    counts["record_limit_reached"] = records >= max_records

    return {
        "schema": "weft-issue-08-passive-rx-telemetry-v1",
        "receiver": receiver,
        "channel_id": channel_id,
        "channel_id_hex": "0x%08x" % channel_id,
        "capture": {
            "file": str(path),
            "link_type": "ieee802.11/radiotap",
            "passive": True,
            "injection": False,
            "max_records": max_records,
        },
        "counts": dict(sorted(counts.items())),
        "phy": overall_phy,
        "by_transmitter": summary_sources,
        "attribution_limits": {
            "possible": True,
            "method": "cleartext WFB data_nonce high byte is source_node, before encrypted payload",
            "not_possible_for": [
                "frames without a valid WFB data header",
                "session frames (no transmitter node in the session header)",
                "air frames lost before this receiver captured them",
            ],
            "drop_semantics": "missing fragment slots are potential gaps only; exact over-air loss requires transmitter totals or native receiver PACKET_LOSS/PKT_SRC logs",
        },
    }


def _parse_int(value: str) -> int:
    try:
        return int(value, 0)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("expected decimal or 0x-prefixed integer") from exc


def _write_json(path: Path, value: Dict[str, object]) -> None:
    if path.exists():
        raise TelemetryError("refusing to overwrite %s" % path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp-%d" % os.getpid())
    try:
        with tmp.open("w", encoding="utf-8") as stream:
            json.dump(value, stream, indent=2, sort_keys=True)
            stream.write("\n")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


def _parse_tcpdump_stats(stderr_text: str) -> Dict[str, int]:
    patterns = {
        "captured": r"^\\s*(\\d+) packets captured\\s*$",
        "received_by_filter": r"^\\s*(\\d+) packets received by filter\\s*$",
        "dropped_by_kernel": r"^\\s*(\\d+) packets dropped by kernel\\s*$",
        "dropped_by_interface": r"^\\s*(\\d+) packets dropped by interface\\s*$",
    }
    result: Dict[str, int] = {}
    for line in stderr_text.splitlines():
        for name, pattern in patterns.items():
            match = re.match(pattern, line)
            if match:
                result[name] = int(match.group(1))
    return result


def _capture(args: argparse.Namespace) -> int:
    output = Path(args.output)
    if output.exists():
        raise TelemetryError("refusing to overwrite %s" % output)
    output.parent.mkdir(parents=True, exist_ok=True)
    if not (1 <= args.duration <= MAX_DURATION):
        raise TelemetryError("duration must be 1..%d seconds" % MAX_DURATION)
    if not (1 <= args.max_frames <= MAX_MAX_FRAMES):
        raise TelemetryError("max_frames must be 1..%d" % MAX_MAX_FRAMES)
    if not (256 <= args.snaplen <= MAX_SNAPLEN):
        raise TelemetryError("snaplen must be %d..%d" % (256, MAX_SNAPLEN))
    if not 0 <= args.channel_id <= 0xFFFFFFFF:
        raise TelemetryError("channel_id must fit uint32")

    # This is the same fixed WFB address/channel predicate used by the native
    # RX path.  No monitor-mode switch (-I), iw, service, or transmitter is
    # started here.
    bpf = "ether[0x0a:2] == 0x5742 and ether[0x0c:4] == 0x%08x" % args.channel_id
    command = [
        args.tcpdump, "-i", args.interface, "-s", str(args.snaplen), "-U",
        "-w", str(output), "-c", str(args.max_frames), bpf,
    ]
    process = subprocess.Popen(command, stderr=subprocess.PIPE, text=True)
    deadline = time.monotonic() + args.duration
    timed_out = False
    try:
        while process.poll() is None and time.monotonic() < deadline:
            time.sleep(0.1)
        if process.poll() is None:
            timed_out = True
            process.send_signal(signal.SIGINT)
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()

    if not output.exists():
        raise TelemetryError("tcpdump produced no pcap: exit=%s" % process.returncode)
    stderr_text = process.stderr.read() if process.stderr is not None else ""
    summary_path = Path(args.summary) if args.summary else output.with_suffix(".json")
    result = summarize_pcap(output, args.receiver, args.channel_id, args.fec_k, args.fec_n)
    result["capture"].update({
        "interface": args.interface,
        "duration_limit_seconds": args.duration,
        "max_frames": args.max_frames,
        "snaplen": args.snaplen,
        "tcpdump_exit_code": process.returncode,
        "duration_limit_reached": timed_out,
        "bpf": bpf,
        "tcpdump_stats": _parse_tcpdump_stats(stderr_text),
    })
    _write_json(summary_path, result)
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if process.returncode in (0, -signal.SIGINT) else process.returncode


def _summarize(args: argparse.Namespace) -> int:
    result = summarize_pcap(Path(args.pcap), args.receiver, args.channel_id, args.fec_k, args.fec_n, args.max_records)
    if args.output:
        _write_json(Path(args.output), result)
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


def make_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    capture = sub.add_parser("capture", help="bounded passive tcpdump then summarize")
    capture.add_argument("--interface", required=True)
    capture.add_argument("--channel-id", required=True, type=_parse_int)
    capture.add_argument("--receiver", required=True)
    capture.add_argument("--output", required=True, help="new classic .pcap path")
    capture.add_argument("--summary", help="new JSON summary path (default: pcap basename.json)")
    capture.add_argument("--duration", type=int, default=DEFAULT_DURATION)
    capture.add_argument("--max-frames", type=int, default=DEFAULT_MAX_FRAMES)
    capture.add_argument("--snaplen", type=int, default=DEFAULT_SNAPLEN)
    capture.add_argument("--fec-k", type=int)
    capture.add_argument("--fec-n", type=int)
    capture.add_argument("--tcpdump", default="tcpdump")
    capture.set_defaults(function=_capture)

    summarize = sub.add_parser("summarize", help="summarize an existing classic .pcap")
    summarize.add_argument("--pcap", required=True)
    summarize.add_argument("--channel-id", required=True, type=_parse_int)
    summarize.add_argument("--receiver", required=True)
    summarize.add_argument("--output")
    summarize.add_argument("--fec-k", type=int)
    summarize.add_argument("--fec-n", type=int)
    summarize.add_argument("--max-records", type=int, default=DEFAULT_MAX_RECORDS)
    summarize.set_defaults(function=_summarize)
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = make_parser().parse_args(argv)
    try:
        return int(args.function(args))
    except (TelemetryError, OSError, subprocess.SubprocessError) as exc:
        print("rx_telemetry: %s" % exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
