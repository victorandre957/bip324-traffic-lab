import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from scripts.run_simulation import BitcoinNode, BitcoinTrafficGenerator, CommandRunner


class FakeNode:
    def __init__(self, name: str, connected_to: tuple[str, ...] = ()):
        self.pod_name = name
        self._connected_to = set(connected_to)

    def p2p_address(self) -> str:
        number = int(self.pod_name.rsplit("-", 1)[1])
        return f"10.0.0.{number}:18444"

    def outbound_peer_addresses(self) -> set[str]:
        return set(self._connected_to)


class ConnectionChurnTest(unittest.TestCase):
    def make_generator(self, event_path: Path | None = None) -> BitcoinTrafficGenerator:
        return BitcoinTrafficGenerator(
            "default",
            CommandRunner(),
            "fixed-seed",
            "small",
            connection_churn=True,
            connection_events_path=event_path,
        )

    def test_lifetime_profiles_are_valid_probabilities(self) -> None:
        profiles = BitcoinTrafficGenerator.connection_lifetime_profiles
        self.assertAlmostEqual(sum(profile.weight for profile in profiles), 1.0)
        self.assertTrue(all(profile.minimum_seconds < profile.maximum_seconds for profile in profiles))
        self.assertAlmostEqual(
            sum(weight for _, weight in BitcoinTrafficGenerator.transient_connection_types),
            1.0,
        )
        self.assertAlmostEqual(
            sum(weight for _, weight in BitcoinTrafficGenerator.transient_transport_types),
            1.0,
        )
        self.assertEqual(BitcoinTrafficGenerator.transient_transport_types, (("v2", 1.0),))

    def test_available_pairs_exclude_backbone_and_non_listening_target(self) -> None:
        generator = self.make_generator()
        generator.active_nodes = [FakeNode(f"tank-{number:04d}") for number in range(1, 6)]

        pairs = {
            (source.pod_name, target.pod_name)
            for source, target in generator._available_churn_pairs()
        }

        self.assertNotIn(("tank-0001", "tank-0002"), pairs)
        self.assertNotIn(("tank-0002", "tank-0001"), pairs)
        self.assertFalse(any(target == "tank-0005" for _, target in pairs))
        self.assertIn(("tank-0001", "tank-0003"), pairs)

    def test_coverage_profile_defers_catch_up_until_capture(self) -> None:
        generator = BitcoinTrafficGenerator(
            "default", CommandRunner(), "fixed-seed", "small", coverage_profile=True
        )
        for name in (
            "_wait_for_nodes", "_cache_node_addresses", "_connect_edges",
            "_collect_network_condition_status", "_wait_for_height", "_fund_nodes",
            "_wait_until_nodes_have_balance", "_prepare_block_output_addresses",
        ):
            setattr(generator, name, Mock())
        for node in generator.nodes:
            node.create_wallet = Mock()
        generator.miner.generate_blocks = Mock()
        generator._join_delayed_nodes = Mock()

        generator.prepare()

        generator._join_delayed_nodes.assert_not_called()

    def test_one_wallet_funding_failure_does_not_abort_capture(self) -> None:
        generator = self.make_generator()
        generator.block_output_addresses = ["address-1", "address-2"]
        generator.miner.send_many = Mock(side_effect=[
            subprocess.CalledProcessError(6, ["bitcoin-cli", "sendmany"],
                                          stderr="error code: -6\nInsufficient funds"),
            "txid",
        ])

        generator._generate_load_transaction()
        self.assertEqual(generator.load_transaction_failures, 1)
        self.assertEqual(generator.consecutive_load_transaction_failures, 1)
        generator._generate_load_transaction()
        self.assertEqual(generator.consecutive_load_transaction_failures, 0)

    def test_repeated_wallet_funding_failures_abort_with_rpc_error(self) -> None:
        generator = self.make_generator()
        generator.block_output_addresses = ["address-1"]
        generator.miner.send_many = Mock(side_effect=subprocess.CalledProcessError(
            6, ["bitcoin-cli", "sendmany"], stderr="Insufficient funds"
        ))

        for _ in range(23):
            generator._generate_load_transaction()
        with self.assertRaisesRegex(RuntimeError, "Insufficient funds"):
            generator._generate_load_transaction()

    def test_connection_events_are_json_lines(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            event_path = Path(temporary_directory) / "events.jsonl"
            generator = self.make_generator(event_path)
            generator._record_connection_event(
                "connected",
                1_700_000_000.0,
                session_id="bitcoin-session-000001",
            )

            event = json.loads(event_path.read_text(encoding="utf-8"))
            self.assertEqual(event["action"], "connected")
            self.assertEqual(event["timestamp"], 1_700_000_000.0)
            self.assertEqual(generator.connection_event_counts, {"connected": 1})

    def test_transient_connection_passes_role_and_transport_to_core(self) -> None:
        source = BitcoinNode("tank-0001", "default", CommandRunner())
        target = BitcoinNode("tank-0002", "default", CommandRunner())
        target._pod_ip = "10.0.0.2"
        target._p2p_port = 18444
        source.cli = Mock()

        source.add_transient_connection(target, "block-relay-only", use_v2_transport=False)

        source.cli.assert_called_once_with(
            "addconnection",
            "10.0.0.2:18444",
            "block-relay-only",
            "false",
        )


if __name__ == "__main__":
    unittest.main()
