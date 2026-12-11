"""Regressions for long mining gaps and wallet mempool cluster exhaustion."""

import json
import subprocess
import unittest
from unittest.mock import Mock

from scripts.run_simulation import BitcoinNode, BitcoinTrafficGenerator, CommandRunner, UserFacingError


class TransactionWorkloadTest(unittest.TestCase):
    def generator(self, timing="mainnet"):
        return BitcoinTrafficGenerator("test", CommandRunner(), "wallet-test", "mainnet-like",
                                       timing_profile=timing)

    def test_payment_requires_confirmed_inputs_and_broadcast_result(self):
        node = BitcoinNode("tank-0001", "test", CommandRunner())
        node.wallet_cli = Mock(return_value='{"complete":true,"txid":"payment"}')
        self.assertEqual(node.send_many({"address": 0.123456789}), "payment")
        args = node.wallet_cli.call_args.args
        self.assertEqual(args[:2], ("-named", "send"))
        self.assertEqual(json.loads(args[2].removeprefix("outputs=")), {"address": 0.12345679})
        self.assertEqual(json.loads(args[3].removeprefix("options=")),
                         {"minconf": 1, "add_to_wallet": True})
        node.wallet_cli.return_value = '{"complete":false,"psbt":"unsigned"}'
        with self.assertRaisesRegex(UserFacingError, "not signed and broadcast"):
            node.send_many({"address": 0.1})

    def test_bulk_addresses_reject_incomplete_or_duplicate_output(self):
        node = BitcoinNode("tank-0001", "test", CommandRunner())
        node.exec = Mock(return_value="a\nb\nc\n")
        self.assertEqual(node.new_addresses(3), ["a", "b", "c"])
        self.assertEqual(node.exec.call_count, 1)
        for output in ("a\nb", "a\na\nb"):
            node.exec.return_value = output
            with self.assertRaisesRegex(UserFacingError, "incomplete or duplicate"):
                node.new_addresses(3)

    def test_fee_shortfall_retries_once_without_dropping_recipients(self):
        node = BitcoinNode("tank-0001", "test", CommandRunner())
        failure = subprocess.CalledProcessError(
            4, ["bitcoin-cli"], stderr="Internal bug detected: Fee needed > fee paid\nwallet/spend.cpp")
        node.wallet_cli = Mock(side_effect=[failure, '{"complete":true,"txid":"recovered"}'])
        outputs = {f"address-{i}": 0.00001 for i in range(252)}
        self.assertEqual(node.send_many(outputs), "recovered")
        self.assertEqual(node.wallet_cli.call_count, 2)
        first, retry = [call.args for call in node.wallet_cli.call_args_list]
        self.assertEqual(first[:3], retry[:3])
        options = json.loads(retry[3].removeprefix("options="))
        self.assertEqual(options, {"minconf": 1, "add_to_wallet": True,
                                   "subtract_fee_from_outputs": list(range(252))})
        self.assertEqual(node.fee_shortfall_recoveries, 1)

    def test_fee_recovery_is_bounded_and_does_not_retry_other_wallet_or_network_errors(self):
        for code, detail, expected_calls in (
            (4, "Internal bug detected: Fee needed > fee paid", 2),
            (4, "another wallet error", 1),
            (6, "Insufficient funds", 1),
            (1, "RPC timeout: Internal bug detected: Fee needed > fee paid", 1),
        ):
            with self.subTest(code=code, detail=detail):
                node = BitcoinNode("tank-0001", "test", CommandRunner())
                node.wallet_cli = Mock(side_effect=subprocess.CalledProcessError(
                    code, ["bitcoin-cli"], stderr=detail))
                with self.assertRaises(subprocess.CalledProcessError):
                    node.send_many({"address": 0.001})
                self.assertEqual(node.wallet_cli.call_count, expected_calls)
                self.assertEqual(node.fee_shortfall_recoveries, 0)

    def test_mainnet_prefunds_miner_and_senders_before_measurement(self):
        traffic = self.generator()
        traffic._wait_for_height = Mock()
        for node in traffic.nodes:
            node.new_addresses = Mock(return_value=[f"{node.pod_name}-{i}" for i in range(2048)])
        traffic.miner.send_many = Mock()
        traffic.miner.generate_blocks = Mock()
        traffic.miner.block_count = Mock(return_value=121)
        traffic._fund_nodes(traffic.traffic_nodes)
        self.assertEqual(traffic.miner.send_many.call_count, 3)
        for call in traffic.miner.send_many.call_args_list:
            self.assertEqual(len(call.args[0]), 2048)
            self.assertEqual(set(call.args[0].values()), {0.05})
        traffic.miner.new_addresses.assert_called_once_with(2048)
        traffic.miner.generate_blocks.assert_called_once_with(1)
        traffic._fund_nodes(traffic.delayed_nodes)
        # Joining the remaining nodes must not fund the miner a second time.
        self.assertEqual(traffic.miner.send_many.call_count, 5)
        traffic.miner.new_addresses.assert_called_once()

    def test_wallet_failure_does_not_suppress_other_senders_or_mine_a_block(self):
        traffic = self.generator()
        senders = [Mock(pod_name=name) for name in traffic.node_names[:3]]
        for sender in senders:
            sender.balance.return_value = 1
            sender.send_many.return_value = "txid"
        senders[0].send_many.side_effect = subprocess.CalledProcessError(
            6, ["bitcoin-cli"], stderr="too many unconfirmed transactions in cluster")
        traffic.active_nodes = senders
        traffic.rng.random = Mock(return_value=0)
        traffic._transaction_outputs = Mock(return_value={"address": 0.001})
        traffic.miner.generate_blocks = Mock()
        traffic._send_mesh_transactions_safely()
        for sender in senders:
            sender.send_many.assert_called_once()
        traffic.miner.generate_blocks.assert_not_called()
        activity = traffic.transaction_workload_metadata()["activity"]["mesh"]
        self.assertEqual(activity[senders[0].pod_name]["failed"], 1)
        self.assertEqual(activity[senders[1].pod_name]["succeeded"], 1)
        self.assertTrue(any("cluster" in error for error in traffic.transaction_quality_errors()))

    def test_quality_rejects_frequent_intermittent_failures_not_only_consecutive(self):
        traffic = self.generator()
        sender = Mock(pod_name="tank-0001")
        failure = subprocess.CalledProcessError(6, ["bitcoin-cli"], stderr="Insufficient funds")
        sender.send_many.side_effect = [failure, "ok"] * 5
        for _ in range(10):
            traffic._submit_transaction(sender, {"address": 0.001}, "block_load")
        stats = traffic.transaction_workload_metadata()["activity"]["block_load"][sender.pod_name]
        self.assertEqual((stats["attempted"], stats["succeeded"], stats["failed"]), (10, 5, 5))
        self.assertEqual(stats["consecutive_failures"], 0)
        self.assertEqual(len(traffic.transaction_quality_errors()), 1)

    def test_unexpected_rpc_errors_are_not_silently_skipped(self):
        traffic = self.generator()
        sender = Mock(pod_name="tank-0001")
        sender.send_many.side_effect = subprocess.CalledProcessError(
            1, ["kubectl"], stderr="pod unreachable")
        with self.assertRaisesRegex(UserFacingError, "pod unreachable"):
            traffic._submit_transaction(sender, {"address": 0.001}, "mesh")


if __name__ == "__main__":
    unittest.main()
