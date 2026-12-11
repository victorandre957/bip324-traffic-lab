import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from scripts.preloaded_chain import (
    ChainPreparationError, PreloadedChain, SteadyStateCoverage, import_chain, observed_activity_coverage,
)
from scripts.run_simulation import BitcoinTrafficGenerator, CommandRunner, SimulationPaths, SimulationRunner, UserFacingError
from scripts.run_training_captures import parse_args


class PreloadedChainTest(unittest.TestCase):
    def test_large_blocks_are_streamed_through_cli_stdin_without_argument_limit(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cli = root / "bitcoin-cli"
            cli.write_text(f'#!{sys.executable}\n'
                           'import sys\n'
                           'assert sys.argv[1:] == ["-stdin", "submitblock"]\n'
                           'block = sys.stdin.read()\n'
                           'assert block.endswith("\\n") and block.count("\\n") == 1\n'
                           'with open(__file__ + ".lengths", "a") as f: f.write(str(len(block)-1) + "\\n")\n')
            cli.chmod(0o755)
            node = Mock(pod_name="large-block-test")
            env = {**os.environ, "PATH": str(root) + os.pathsep + os.environ["PATH"]}
            def execute(*arguments, input_text):
                return subprocess.run(arguments, input=input_text, text=True, capture_output=True,
                                      env=env, check=True, timeout=10).stdout
            node.exec_input.side_effect = execute
            blocks = ["a" * 161146, "b" * 1048576, "c" * 200]
            raw = "\n".join(blocks) + "\n"
            old = 'set -eu; while IFS= read -r block; do bitcoin-cli submitblock "$block"; done'
            failed = subprocess.run(["sh", "-c", old], input=raw, text=True, capture_output=True, env=env)
            self.assertEqual(failed.returncode, 126)
            self.assertIn("Argument list too long", failed.stderr)
            import_chain(node, raw)
            self.assertEqual((root / "bitcoin-cli.lengths").read_text().splitlines(),
                             [str(len(block)) for block in blocks])

    def test_import_surfaces_remote_stderr(self):
        node = Mock(pod_name="tank-0002")
        node.exec_input.side_effect = subprocess.CalledProcessError(126, ["sh"], stderr="remote diagnostic")
        with self.assertRaisesRegex(ChainPreparationError, "exit 126.*remote diagnostic"):
            import_chain(node, "abcd\n")

    def test_spaced_blocks_and_thirty_minute_coverage(self):
        traffic = BitcoinTrafficGenerator("test", CommandRunner(), "seed", "small", timing_profile="spaced")
        intervals = [traffic._next_block_interval() for _ in range(1000)]
        self.assertTrue(all(120 <= value <= 180 for value in intervals))
        self.assertAlmostEqual(sum(intervals) / len(intervals), 150, delta=2)
        coverage = SteadyStateCoverage(Mock(), [Mock()], [{"hash": str(i)} for i in range(40)], "seed")
        coverage.begin(100.01, 1900)
        self.assertEqual(coverage.expected, 30)

    def test_preload_refuses_live_peers_or_existing_data(self):
        miner = Mock(pod_name="miner")
        miner.peer_info.return_value = [{"id": 0}]
        chain = PreloadedChain([miner], miner, [miner], 100, Mock(), "seed")
        with self.assertRaisesRegex(ChainPreparationError, "isolated"):
            chain.prepare()
        miner.peer_info.return_value = []
        miner.block_count.return_value = 10
        with self.assertRaisesRegex(ChainPreparationError, "nonempty"):
            chain.prepare()
        miner.generate_blocks.assert_not_called()

    def test_raw_blocks_use_stdin_not_p2p_or_shell_interpolation(self):
        node = Mock()
        import_chain(node, "abcd\n0123\n")
        node.exec_input.assert_called_once()
        self.assertEqual(node.exec_input.call_args.kwargs["input_text"], "abcd\n0123\n")
        self.assertNotIn("abcd", " ".join(node.exec_input.call_args.args))
        node.add_peer.assert_not_called()

    def test_mixed_join_does_not_mine_an_extra_funding_block_during_capture(self):
        traffic = BitcoinTrafficGenerator("test", CommandRunner(), "seed", "small",
                                          node_start_profile="mixed")
        traffic.miner.block_count = Mock(return_value=800)
        traffic._connect_edges = Mock()
        traffic._wait_for_height = Mock()
        traffic._wait_until_nodes_have_balance = Mock()
        traffic._fund_nodes = Mock()
        traffic._join_delayed_nodes()
        traffic._fund_nodes.assert_not_called()
        self.assertTrue(traffic.delayed_nodes_joined)

    def test_seeded_schedule_covers_whole_window_and_distinct_blocks(self):
        history = [{"hash": str(i)} for i in range(40)]
        controllers = [SteadyStateCoverage(Mock(), [Mock()], history, "seed") for _ in range(2)]
        for coverage in controllers:
            coverage.begin(100.01, 3700)
            self.assertEqual(coverage.expected, 30)
            self.assertEqual(len({b["hash"] for _, b, _ in coverage.schedule}), 30)
            self.assertGreater(min(t for t, _, _ in coverage.schedule), 460)
            self.assertLess(max(t for t, _, _ in coverage.schedule), 3340)
        self.assertEqual([t for t, _, _ in controllers[0].schedule],
                         [t for t, _, _ in controllers[1].schedule])
        coverage = controllers[0]
        coverage.events = [{"action": "received", "phase": "measurement", "timestamp": t}
                           for t, _, _ in coverage.schedule]
        self.assertEqual(coverage.quality_errors(100.01, 3700), [])
        coverage.events.pop()
        self.assertTrue(coverage.quality_errors(100.01, 3700))

    def test_young_or_v1_connection_cannot_satisfy_late_coverage(self):
        receiver, source = Mock(), Mock()
        source.pod_ip.return_value = "10.0.0.1"
        source.pod_name = "source"
        receiver.pod_name = "receiver"
        receiver.peer_info.return_value = [{"addr": "10.0.0.1:18444", "conntime": 50,
                                            "transport_protocol_type": "v2"}]
        coverage = SteadyStateCoverage(receiver, [source], [], "seed")
        with patch("scripts.preloaded_chain.time.monotonic", side_effect=[0, 1, 61]), \
             patch("scripts.preloaded_chain.time.time", return_value=60), \
             patch("scripts.preloaded_chain.time.sleep"):
            with self.assertRaisesRegex(ChainPreparationError, "mature v2"):
                coverage._peer(source, 120)

    def test_logs_must_confirm_actual_messages_in_each_third(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            lines = []
            for timestamp in [10, 40, 70]:
                from datetime import datetime, timezone
                date = datetime.fromtimestamp(timestamp, timezone.utc).isoformat().replace("+00:00", "Z")
                for kind in ["inv", "getdata", "tx", "block"]:
                    lines.append(f"{date} [*] [net] received: {kind} (200 bytes) peer=0")
            path = root / "tank-0001-debug.log"
            path.write_text("\n".join(lines))
            self.assertEqual(observed_activity_coverage(root, 0, 90)["errors"], [])
            path.write_text("\n".join(lines[:-1]))
            self.assertEqual(observed_activity_coverage(root, 0, 90)["errors"],
                             ["No received block message in measurement third 3"])

    def test_batch_requires_long_enough_mixed_profile(self):
        with patch("sys.argv", ["batch", "1", "--steady-state-coverage"]):
            with self.assertRaises(SystemExit):
                parse_args()
        with patch("sys.argv", ["batch", "20", "--duration", "60", "--max-wall-minutes", "0",
                                "--node-start-profile", "mixed", "--steady-state-coverage"]):
            args = parse_args()
        self.assertEqual(args.node_start_profile, "mixed")
        self.assertTrue(args.steady_state_coverage)

    def test_pruning_config_only_changes_staged_receiver(self):
        lab = Path(__file__).resolve().parents[1]
        original = (lab / "network.yaml").read_text()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            runner = SimulationRunner(10, "unit-test", SimulationPaths(lab.parent, lab, root, Path("warnet")),
                                      seed="seed", node_start_profile="mixed", steady_state_coverage=True)
            runner._run_directory = root
            runner.commands = Mock()
            runner._deploy_network()
            staged = (root / "deployment/network.yaml").read_text()
            self.assertEqual(staged.count("      prune=1"), 1)
            self.assertIn("uacomment=bip324-lab-traffic-a\n      prune=1\n      fastprune=1", staged)
        self.assertEqual((lab / "network.yaml").read_text(), original)
