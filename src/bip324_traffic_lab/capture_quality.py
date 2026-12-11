"""Acceptance checks for lab artifacts; no imports from analysis or ML."""

from collections import Counter
import json
from pathlib import Path
import re
import struct

CLIENT_ROLES = {
    "http-client": "http",
    "https-client": "https",
    "tor-client": "tor",
    "torrent-client": "bittorrent",
    "streaming-client": "udp-streaming",
    "obfs4-client": "obfs4-shaped",
}


def noise_metrics(text, since=0.0, until=float("inf")):
    records = []
    for line in text.splitlines():
        if "NOISE_METRIC " not in line:
            continue
        try:
            row = json.loads(line.split("NOISE_METRIC ", 1)[1])
            if since <= float(row["timestamp"]) <= until:
                records.append(row)
        except (ValueError, KeyError, TypeError):
            continue
    return records


def inspect_pcap(path):
    """Check every record, including non-IP frames. Never ignore a truncated tail."""
    magic_formats = {
        b"\xd4\xc3\xb2\xa1": ("<", 1e6),
        b"\xa1\xb2\xc3\xd4": (">", 1e6),
        b"\x4d\x3c\xb2\xa1": ("<", 1e9),
        b"\xa1\xb2\x3c\x4d": (">", 1e9),
    }
    count = original_bytes = captured_bytes = oversized = 0
    first = last = None
    protocols = Counter()
    with Path(path).open("rb") as source:
        header = source.read(24)
        if len(header) != 24 or header[:4] not in magic_formats:
            raise ValueError("invalid or unsupported PCAP header")
        endian, scale = magic_formats[header[:4]]
        _, major, minor, _, _, snaplen, linktype = struct.unpack(endian + "IHHIIII", header)
        if (major, minor, linktype) != (2, 4, 1):
            raise ValueError("expected Ethernet PCAP v2.4")
        while raw := source.read(16):
            if len(raw) != 16:
                raise ValueError("truncated PCAP record header")
            sec, fraction, included, original = struct.unpack(endian + "IIII", raw)
            if included > snaplen or included > original or included > 1024 * 1024:
                raise ValueError("invalid PCAP record lengths")
            data = source.read(included)
            if len(data) != included:
                raise ValueError("truncated PCAP packet")
            timestamp = sec + fraction / scale
            first = timestamp if first is None else min(first, timestamp)
            last = timestamp if last is None else max(last, timestamp)
            count += 1
            original_bytes += original
            captured_bytes += included
            oversized += original > 1522
            if len(data) > 34 and data[12:14] == b"\x08\x00":
                protocols[{6: "TCP", 17: "UDP"}.get(data[23], "other-ipv4")] += 1
            else:
                protocols["other"] += 1
    return {
        "records": count,
        "original_bytes": original_bytes,
        "captured_bytes": captured_bytes,
        "first_timestamp": first,
        "last_timestamp": last,
        "duration_seconds": (last - first) if count else 0,
        "frames_over_1522_bytes": oversized,
        "protocol_packets": dict(protocols),
    }


def evaluate_capture(run_dir, pods, started, ended, expected_seconds, churn=False):
    run_dir = Path(run_dir)
    errors = []
    pcap = {}
    try:
        pcap = inspect_pcap(run_dir / "isp-capture.pcap")
        if pcap["records"] == 0 or pcap["duration_seconds"] < expected_seconds * 0.95:
            errors.append("capture is empty or shorter than 95% of requested duration")
        if pcap["frames_over_1522_bytes"]:
            errors.append(
                "oversized Ethernet frames: offloads/MTU must be checked before accepting wire-size features"
            )
    except (OSError, ValueError) as error:
        errors.append(str(error))
    stats_path = run_dir / "tcpdump-stats.log"
    stats = stats_path.read_text() if stats_path.exists() else ""
    drops = re.search(r"(\d+) packets dropped by kernel", stats)
    captured = re.search(r"(\d+) packets captured", stats)
    if not drops or int(drops[1]) != 0:
        errors.append("missing tcpdump drop statistics or nonzero kernel drops")
    if not captured or int(captured[1]) != pcap.get("records"):
        errors.append("tcpdump packet count does not match complete PCAP records")
    for name in ["ip-map.txt", "capture-environment.txt"] + [
        f"tank-{i:04d}-debug.log" for i in range(1, 6)
    ]:
        if not (run_dir / name).is_file() or (run_dir / name).stat().st_size == 0:
            errors.append(f"missing or empty artifact: {name}")
    clients = {}
    for pod in pods.get("items", []):
        name = pod["metadata"]["name"]
        if any(
            c.get("restartCount", 0) for c in pod.get("status", {}).get("containerStatuses", [])
        ):
            errors.append(f"container restarted: {name}")
        role = pod["metadata"].get("labels", {}).get("role")
        if role not in CLIENT_ROLES:
            continue
        path = run_dir / f"{name}.log"
        rows = noise_metrics(path.read_text() if path.exists() else "", started, ended)
        useful = [
            r
            for r in rows
            if r.get("ok") is True
            and r.get("protocol") == CLIENT_ROLES[role]
            and r.get("received_bytes", 0) + r.get("sent_bytes", 0) > 0
        ]
        failures = sum(r.get("ok") is False for r in rows)
        stale = not useful or ended - max(r["timestamp"] for r in useful) > min(
            180, expected_seconds
        )
        clients[name] = {
            "protocol": CLIENT_ROLES[role],
            "successful_observations": len(useful),
            "failures": failures,
            "stale": stale,
        }
        if stale or failures / max(1, failures + len(useful)) > 0.1:
            errors.append(
                f"noise client missing useful traffic, stale, or >10% failed observations: {name}"
            )
    families = {v["protocol"] for v in clients.values()}
    if families != set(CLIENT_ROLES.values()):
        errors.append("one or more required noise families are missing")
    if churn:
        path = run_dir / "connection-events.jsonl"
        try:
            events = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
            connected = [
                e
                for e in events
                if e.get("action") == "connected" and started <= e["timestamp"] <= ended
            ]
            if not connected or any(
                e.get("transport_protocol") not in {"v1", "v2"} for e in connected
            ):
                errors.append("no confirmed transient connections, or unknown negotiated transport")
        except (OSError, ValueError, KeyError):
            errors.append("missing or invalid connection lifecycle artifact")
    return {
        "accepted": not errors,
        "errors": errors,
        "pcap": pcap,
        "noise_clients": clients,
        "policy": "Capture quality only; no guarantee of mainnet representativeness.",
    }
