#!/usr/bin/env python3
"""Offline-only tests for rx_telemetry.py; no interface or capture is used."""

import importlib.util
from pathlib import Path
import struct
import tempfile
import unittest


HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location("rx_telemetry", HERE / "rx_telemetry.py")
rx = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(rx)


CHANNEL_ID = 0x00009501


def radiotap(mcs=4, short_gi=True, rssi=-47, noise=-90):
    # flags, channel, signal, noise, antenna, MCS.  The offsets exercise the
    # same alignment rules used by src/rx.cpp's iterator.
    present = (1 << 1) | (1 << 3) | (1 << 5) | (1 << 6) | (1 << 11) | (1 << 19)
    body = bytearray()
    body += b"\x00"                    # flags at offset 8
    body += b"\x00"                    # pad to offset 10
    body += struct.pack("<HH", 5745, 0) # channel
    body += struct.pack("b", rssi)
    body += struct.pack("b", noise)
    body += b"\x00"                    # antenna
    body += bytes((0x07, 0x04 if short_gi else 0x00, mcs))
    return struct.pack("<BBHI", 0, 0, 8 + len(body), present) + body


def wfb_frame(source, block, fragment, *, session=7, mcs=4, short_gi=True):
    header = bytearray(24)
    address = b"WB" + CHANNEL_ID.to_bytes(4, "big")
    header[10:16] = address
    header[16:22] = address
    nonce = (source << 56) | (block << 8) | fragment
    wfb = b"\x01WB\x01" + session.to_bytes(8, "big") + nonce.to_bytes(8, "big")
    return radiotap(mcs=mcs, short_gi=short_gi) + bytes(header) + wfb


def write_pcap(path, packets):
    with path.open("wb") as stream:
        stream.write(struct.pack("<IHHIIII", 0xA1B2C3D4, 2, 4, 0, 0, 256, 127))
        for index, packet in enumerate(packets, 1):
            stream.write(struct.pack("<IIII", 1700000000, index, len(packet), len(packet)))
            stream.write(packet)


class RxTelemetryTest(unittest.TestCase):
    def test_radiotap_readback(self):
        value = rx.parse_radiotap(radiotap(mcs=6, short_gi=True, rssi=-51))
        self.assertEqual(value["mcs"], 6)
        self.assertEqual(value["bandwidth_mhz"], 20)
        self.assertEqual(value["guard_interval"], "short")
        self.assertEqual(value["rssi_dbm"], [-51])
        self.assertEqual(value["frequency_mhz"], 5745)

    def test_per_receiver_and_source_coverage(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sample.pcap"
            packets = [
                wfb_frame(2, 10, 0),
                wfb_frame(2, 10, 0),  # duplicate is counted, not coverage
                wfb_frame(3, 10, 0, mcs=3, short_gi=False),
                wfb_frame(3, 10, 1, mcs=3, short_gi=False),
            ]
            write_pcap(path, packets)
            result = rx.summarize_pcap(path, "fl02", CHANNEL_ID, fec_k=2, fec_n=3)

        self.assertEqual(result["receiver"], "fl02")
        self.assertEqual(result["counts"]["data"], 4)
        self.assertEqual(result["by_transmitter"]["2"]["duplicate_fragments"], 1)
        self.assertEqual(result["by_transmitter"]["2"]["fragment_coverage"]["coverage_pct"], 33.33)
        self.assertEqual(result["by_transmitter"]["3"]["fec_threshold"]["blocks_at_or_above_k"], 1)
        self.assertEqual(result["by_transmitter"]["3"]["phy"]["guard_interval"]["long"], 2)
        self.assertEqual(result["by_transmitter"]["2"]["phy"]["rssi_dbm"]["min"], -47)

    def test_channel_filter_is_applied_offline(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sample.pcap"
            other = bytearray(wfb_frame(2, 10, 0))
            # Change both WFB address channel fields without changing payload.
            wrong = (0x00009502).to_bytes(4, "big")
            rtap_len = rx.parse_radiotap(other)["length"]
            other[rtap_len + 12:rtap_len + 16] = wrong
            other[rtap_len + 18:rtap_len + 22] = wrong
            write_pcap(path, [bytes(other), wfb_frame(2, 10, 0)])
            result = rx.summarize_pcap(path, "fl02", CHANNEL_ID)
        self.assertEqual(result["counts"]["data"], 1)
        self.assertEqual(result["counts"]["outside_wfb_stream"], 1)


if __name__ == "__main__":
    unittest.main()
