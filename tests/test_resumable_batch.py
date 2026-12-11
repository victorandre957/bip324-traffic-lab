import argparse
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
import subprocess
import signal

from scripts.run_training_captures import can_start_capture, completed_seeds, main, parse_args, stop_process_group
from scripts.run_simulation import SimulationPaths, SimulationRunner, UserFacingError


class BatchTest(unittest.TestCase):
    def test_unlimited_session_accepts_sixty_minute_captures(self):
        with patch("sys.argv", ["run_training_captures.py", "100", "--duration", "60",
                                "--max-wall-minutes", "0"]):
            args = parse_args()
        self.assertEqual((args.count, args.duration, args.max_wall_minutes), (100, 60, 0))

    def test_unlimited_session_starts_next_seed_after_acceptance(self):
        with tempfile.TemporaryDirectory() as directory:
            args = argparse.Namespace(
                count=2, duration=60, seed_prefix="vm", start_index=1,
                noise_profile="background-heavy", block_profile="mixed",
                timing_profile="accelerated", bitcoin_image="bitcoin:test",
                dataset_purpose="training", p2p_port_mode="fixed",
                coverage_profile=False,
                node_start_profile="fresh", steady_state_coverage=False,
                output_dir=Path(directory), max_wall_minutes=0,
                overhead_reserve_minutes=10, shutdown_grace_seconds=90,
            )
            process = Mock()
            process.wait.return_value = 0
            def launch(command, **kwargs):
                manifest = json.loads((Path(directory) / "batch-seeds.json").read_text())
                label = command[command.index("--seed") + 1]
                actual = command[command.index("--random-seed") + 1]
                saved = manifest["batches"]["vm"]["positions"][str(int(label.rsplit("-", 1)[1]))]
                self.assertEqual(actual, saved["random_seed"])
                self.assertEqual(len(actual), 32)
                return process
            with patch("scripts.run_training_captures.parse_args", return_value=args), \
                 patch("scripts.run_training_captures.source_signature", return_value="hash"), \
                 patch("scripts.run_training_captures.completed_seeds", side_effect=[
                     set(), {"vm-001"}, {"vm-001", "vm-002"}]), \
                 patch("scripts.run_training_captures.subprocess.Popen", side_effect=launch) as popen:
                main()
            self.assertEqual(popen.call_count, 2)
            self.assertEqual(process.wait.call_count, 2)
            self.assertTrue(all(call.kwargs["timeout"] is None for call in process.wait.call_args_list))

    def test_admission_includes_overhead(self):
        self.assertTrue(can_start_capture(1800, 20, 10))
        self.assertFalse(can_start_capture(1799, 20, 10))
        self.assertFalse(can_start_capture(60, 20, 10))

    def test_resume_skips_only_accepted_and_compatible_artifacts(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            run = root / "run-test"
            run.mkdir()
            expected = {"seed-001": {"duration_minutes": 20, "source_signature": "abc"}}
            metadata = {"seed": "seed-001", "status": "finished", **expected["seed-001"]}
            (run / "metadata.json").write_text(json.dumps(metadata))
            (run / "capture-quality.json").write_text('{"accepted":true}')
            self.assertEqual(completed_seeds(root, expected), set())
            for name in ["isp-capture.pcap", "ip-map.txt", "tcpdump-stats.log", "connection-events.jsonl"]:
                (run/name).write_text("artifact")
            self.assertEqual(completed_seeds(root, expected), {"seed-001"})
            expected["seed-001"]["source_signature"] = "changed"
            with self.assertRaisesRegex(ValueError, "different configuration"):
                completed_seeds(root, expected)
            (run / "capture-quality.json").write_text('{"accepted":false}')
            self.assertEqual(completed_seeds(root, expected), set())

    def test_timeout_signals_process_group_then_enforces_deadline(self):
        process = Mock(pid=123)
        process.poll.return_value = None
        process.wait.side_effect = [subprocess.TimeoutExpired("capture", 5), 0]
        with patch("scripts.run_training_captures.os.killpg") as kill:
            stop_process_group(process, 5)
        self.assertEqual(kill.call_args_list[0].args, (123, signal.SIGINT))
        self.assertEqual(kill.call_args_list[1].args, (123, signal.SIGKILL))

    def test_randomized_port_cannot_be_training_and_must_be_observed(self):
        root = Path("/tmp/unused-lab-test")
        paths = SimulationPaths(root, root, root, root)
        with self.assertRaises(UserFacingError):
            SimulationRunner(20, "test", paths, p2p_port_mode="randomized")
        runner = SimulationRunner(20, "test", paths, p2p_port_mode="randomized", dataset_purpose="validation-only")
        runner.bitcoin_node_addresses = {"tank-0001": {"p2p_port": 18444, "p2p_port_source": "default-regtest"}}
        with self.assertRaises(UserFacingError):
            runner._validate_p2p_ports()
        runner.bitcoin_node_addresses["tank-0001"] = {"p2p_port": 51000, "p2p_port_source": "settings.json randomizedp2pport"}
        runner._validate_p2p_ports()


if __name__ == "__main__":
    unittest.main()
