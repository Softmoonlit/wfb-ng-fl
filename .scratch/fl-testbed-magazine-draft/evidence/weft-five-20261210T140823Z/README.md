# WEFT issue 08: passive per-receiver WFB telemetry

> 这是接收端被动观测工具的说明；本批五端训练结果、证据边界与复核入口见 [RESULTS.md](RESULTS.md)。

This directory contains an evidence-local collector and offline summarizer. It does not modify WFB-NG runtime code, systemd units, radio configuration, monitor mode, or services. The `capture` subcommand only opens the interface already prepared by the parent execution owner and starts an installed `tcpdump`; it never uses `iw`, `-I`, raw injection, or a WFB transmitter.

## What is read back

`rx_telemetry.py` parses the native WFB Radiotap/802.11 framing and emits one JSON record per receiver. It reports:

- receiver label and WFB `channel_id`;
- Radiotap MCS, channel width, guard interval, frequency, antenna index, and RSSI/noise min/mean/max;
- WFB frame-type counts, bad-FCS/self-injected/parse counts, and frames outside the selected WFB stream;
- tcpdump’s own `captured`, `received_by_filter`, `dropped_by_kernel`, and `dropped_by_interface` counters when the bounded capture command completes;
- per-WFB-source-node data-frame counts, session count, unique blocks/fragments, and duplicate fragments;
- when `--fec-k/--fec-n` are supplied, observed-fragment coverage, potential missing fragment slots, and blocks at/above the FEC `k` threshold.

The WFB stream filter follows the existing native RX predicate (`src/rx.cpp`): a WFB address prefix and the big-endian channel ID in the 802.11 address. The parser checks both WFB addresses again before counting a frame. The captured payload is truncated to 256 bytes by default, which is sufficient for Radiotap, the 24-byte 802.11 header, and the 20-byte clear WFB data header; application payload is not retained.

## Parent-owned hardware command

Run once on each receiver after the parent has already prepared its monitor interface. This command is intentionally not run as part of this change:

```sh
TELEMETRY="$PWD/.scratch/fl-testbed-magazine-draft/evidence/weft-five-20261210T140823Z/rx_telemetry.py"
OUT="$PWD/.scratch/fl-testbed-magazine-draft/evidence/weft-five-20261210T140823Z"

python3 "$TELEMETRY" capture \
  --interface <existing-monitor-interface> \
  --receiver fl02 \
  --channel-id 0x<LINK_ID_AND_PORT> \
  --duration 20 \
  --max-frames 4000 \
  --snaplen 256 \
  --fec-k 8 --fec-n 12 \
  --output "$OUT/fl02-rx.pcap" \
  --summary "$OUT/fl02-rx.json"
```

Use a distinct receiver label and output path for every board (`fl00`, `fl01`, etc.). The output path must not already exist; the tool refuses overwrite. If `tcpdump` needs privilege, invoke the command under the parent’s approved privilege boundary, for example `sudo -E python3 ...`; the tool itself does not silently invoke `sudo`.

The default bound is 20 seconds, 4,000 records, and 256-byte snaplen (about 1.1 MiB worst-case classic-pcap data plus a small JSON file). The hard limits are 600 seconds, 10,000 records, and 2,048-byte snaplen. A bounded capture can end either at the duration limit or when its packet cap is reached. `tcpdump`’s exit status is retained in the JSON.

An existing capture can be summarized without touching a radio:

```sh
python3 "$TELEMETRY" summarize \
  --pcap "$OUT/fl02-rx.pcap" \
  --receiver fl02 \
  --channel-id 0x<LINK_ID_AND_PORT> \
  --fec-k 8 --fec-n 12 \
  --output "$OUT/fl02-rx.json"
```

The parser intentionally accepts classic libpcap with DLT `IEEE802_11_RADIO` (the format produced by this `tcpdump -w` command). It does not claim to parse arbitrary pcapng/vendor Radiotap namespaces.

## Attribution and drop semantics

Per-transmitter attribution is possible for valid WFB data frames: the cleartext `data_nonce` high byte is `source_node`, even though the FEC payload is encrypted. The summarizer keys blocks by `(session_id, source-local-block-index)` and attributes the fragment to that source. Control frames can also carry a source node; session-key frames do not, so those are receiver-level only. Malformed/non-WFB frames cannot be attributed.

The `potential_missing_fragment_slots` value is a coverage lower bound for the observed blocks (`unique fragments / (observed blocks × fec_n)`). It is not an exact air-loss count: the capture may begin or end mid-block, frames may be lost before the capture socket, and FEC duplicates/recovery are not visible from a passive capture. The capture JSON also preserves tcpdump’s kernel/interface drop counters when tcpdump reports them. Exact post-reassembly packet loss remains the native receiver’s `PACKET_LOSS`/`PKT_SRC` telemetry in `src/rx.cpp`/`src/rx.hpp`; correlate that with this per-receiver PHY summary when available. The JSON states this caveat explicitly.

## Offline test

No interface, packet socket, service, or transmitter is touched by the test. It creates a tiny synthetic classic-pcap in a temporary directory:

```sh
python3 .scratch/fl-testbed-magazine-draft/evidence/weft-five-20261210T140823Z/test_rx_telemetry.py
```

Expected result: `Ran 3 tests ... OK`.
