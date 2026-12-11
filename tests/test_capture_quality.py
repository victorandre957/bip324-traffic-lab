import json
from pathlib import Path
import struct
import tempfile
import unittest

from scripts.capture_quality import CLIENT_ROLES, evaluate_capture, inspect_pcap, noise_metrics


def write_pcap(path, times=(100, 160), truncated=False, oversized=False):
    with path.open("wb") as stream:
        stream.write(struct.pack("<IHHIIII", 0xa1b23c4d, 2, 4, 0, 0, 256, 1))
        for timestamp in times:
            payload = b"\0" * 60
            stream.write(struct.pack("<IIII", timestamp, 0, len(payload), 9000 if oversized else len(payload)))
            stream.write(payload[:-1] if truncated else payload)


class CaptureQualityTest(unittest.TestCase):
    def fixture(self, directory):
        root = Path(directory)
        write_pcap(root / "isp-capture.pcap")
        (root / "tcpdump-stats.log").write_text("2 packets captured\n0 packets dropped by kernel\n")
        for name in ["ip-map.txt", "capture-environment.txt"] + [f"tank-{i:04d}-debug.log" for i in range(1, 6)]:
            (root / name).write_text("test artifact\n")
        pods = {"items": []}
        for role, protocol in CLIENT_ROLES.items():
            name = f"noise-{role}"
            pods["items"].append({"metadata": {"name": name, "labels": {"role": role}},
                                  "status": {"containerStatuses": [{"restartCount": 0}]}})
            (root / f"{name}.log").write_text("NOISE_METRIC " + json.dumps({
                "timestamp": 155, "protocol": protocol, "ok": True, "received_bytes": 100}))
        return root, pods

    def test_valid_capture_requires_all_noise_families(self):
        with tempfile.TemporaryDirectory() as directory:
            root, pods = self.fixture(directory)
            self.assertTrue(evaluate_capture(root, pods, 100, 160, 60)["accepted"])
            (root / "noise-tor-client.log").write_text("Bootstrapped 100%\n")
            report = evaluate_capture(root, pods, 100, 160, 60)
            self.assertFalse(report["accepted"])
            self.assertTrue(any("tor-client" in error for error in report["errors"]))

    def test_warmup_success_cannot_validate_measurement(self):
        with tempfile.TemporaryDirectory() as directory:
            root, pods = self.fixture(directory)
            self.assertFalse(evaluate_capture(root, pods, 156, 216, 60)["accepted"])

    def test_restarts_drops_and_short_capture_reject_run(self):
        with tempfile.TemporaryDirectory() as directory:
            root, pods = self.fixture(directory)
            pods["items"][0]["status"]["containerStatuses"][0]["restartCount"] = 1
            (root / "tcpdump-stats.log").write_text("2 packets captured\n3 packets dropped by kernel\n")
            report = evaluate_capture(root, pods, 100, 160, 120)
            self.assertFalse(report["accepted"])
            self.assertGreaterEqual(len(report["errors"]), 3)

    def test_truncated_tail_and_offloads_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root, pods = self.fixture(directory)
            write_pcap(root / "isp-capture.pcap", times=(100,), truncated=True)
            with self.assertRaisesRegex(ValueError, "truncated"):
                inspect_pcap(root / "isp-capture.pcap")
            write_pcap(root / "isp-capture.pcap", oversized=True)
            self.assertFalse(evaluate_capture(root, pods, 100, 160, 60)["accepted"])

    def test_unknown_transport_is_not_an_accepted_label(self):
        with tempfile.TemporaryDirectory() as directory:
            root, pods = self.fixture(directory)
            path = root / "connection-events.jsonl"
            path.write_text(json.dumps({"action": "connected", "timestamp": 120,
                                        "transport_protocol": "detecting"}))
            self.assertFalse(evaluate_capture(root, pods, 100, 160, 60, churn=True)["accepted"])

    def test_log_parser_handles_kubectl_prefixes_and_invalid_rows(self):
        line = '[pod/test] NOISE_METRIC {"timestamp": 123, "ok": true}'
        self.assertEqual(len(noise_metrics(line + '\nNOISE_METRIC invalid', 100, 130)), 1)
        self.assertEqual(noise_metrics(line, 124), [])


if __name__ == "__main__":
    unittest.main()
