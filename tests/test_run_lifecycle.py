import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from scripts.run_simulation import BitcoinTrafficGenerator, CommandRunner, SimulationPaths, SimulationRunner, UserFacingError


class LifecycleTest(unittest.TestCase):
    def runner(self, directory):
        root = Path(directory)
        paths = SimulationPaths(root, root, root / "results", root / "warnet")
        runner = SimulationRunner(1, "test-exclusive", paths, seed="test", block_profile="small")
        runner.commands = Mock()
        runner._check_prerequisites = Mock()
        runner._check_local_images = Mock()
        return runner

    def test_existing_lab_is_rejected_and_never_deleted(self):
        with tempfile.TemporaryDirectory() as directory:
            runner = self.runner(directory)
            runner.commands.output.return_value = json.dumps({"items": [{
                "metadata": {"namespace": "old", "name": "noise-generator-old"}}]})
            with self.assertRaisesRegex(UserFacingError, "contaminate"):
                runner.run()
            commands = [call.args for call in runner.commands.run.call_args_list]
            self.assertFalse(any("namespace" in c and "delete" in c for c in commands))
            self.assertTrue(any("configmap" in c and "delete" in c for c in commands))
            self.assertEqual(json.loads(next((Path(directory)/"results").glob("run-*/metadata.json")).read_text())["status"], "failed")

    def test_failed_cluster_lock_is_not_removed(self):
        with tempfile.TemporaryDirectory() as directory:
            runner = self.runner(directory)
            runner.commands.run.side_effect = subprocess.CalledProcessError(1, "lock already exists")
            runner.commands.output.return_value = json.dumps({"data": {"host": "another-host", "namespace": "existing-run"}})
            with self.assertRaisesRegex(UserFacingError, "another-host.*existing-run"):
                runner.run()
            self.assertEqual(runner.commands.run.call_count, 1)

    def test_copy_failure_cannot_be_finished_and_cleanup_runs(self):
        with tempfile.TemporaryDirectory() as directory:
            runner = self.runner(directory)
            def isolate():
                runner._owns_namespace = True
                runner._owns_cluster_lock = True
            runner._isolate_run = isolate
            for name in ["_deploy_network", "_wait_for_scenario_ready", "_start_obfs4_noise",
                         "_wait_for_noise_traffic", "_run_capture_window", "_stop_packet_capture"]:
                setattr(runner, name, Mock())
            runner._pods = Mock(return_value={"items": [{"status": {"podIP": "10.0.0.1"}}]})
            runner._record_provenance = lambda traffic: runner.runtime_provenance.update(node_name="node")
            runner._collect_results = Mock(side_effect=OSError("copy failed"))
            traffic = Mock()
            traffic.node_addresses = {}
            traffic.network_condition_status = {"node": {"applied": True}}
            traffic.transaction_workload_metadata.return_value = {}
            traffic.transaction_quality_errors.return_value = []
            with patch("scripts.run_simulation.BitcoinTrafficGenerator", return_value=traffic) as factory, \
                 patch("scripts.run_simulation.SnifferDeployment") as sniffer:
                # Metadata reads class profile fields, so preserve them on the patched constructor.
                factory.delayed_node_names = BitcoinTrafficGenerator.delayed_node_names
                factory.initial_topology_edges = BitcoinTrafficGenerator.initial_topology_edges
                factory.delayed_topology_edges = BitcoinTrafficGenerator.delayed_topology_edges
                factory.configured_network_conditions = BitcoinTrafficGenerator.configured_network_conditions
                factory.profile_metadata.return_value = {}
                factory.block_profile_metadata.return_value = {}
                sniffer.return_value.deploy.return_value = "sniffer"
                with self.assertRaisesRegex(UserFacingError, "rejected"):
                    runner.run()
            metadata = json.loads(next((Path(directory)/"results").glob("run-*/metadata.json")).read_text())
            self.assertEqual(metadata["status"], "failed")
            self.assertFalse(metadata["capture_quality"]["accepted"])
            self.assertTrue(any("delete" in c.args and "namespace" in c.args for c in runner.commands.run.call_args_list))

    def test_detecting_transport_is_not_reported_as_connected(self):
        traffic = BitcoinTrafficGenerator("test", CommandRunner(), "seed", "small")
        source = Mock()
        source.outbound_connection_to.return_value = {"transport_protocol_type": "detecting"}
        with patch("scripts.run_simulation.time.sleep"):
            self.assertIsNone(traffic._wait_for_outbound_connection(source, Mock()))

    def test_realistic_timing_and_mining_have_no_forced_premine_burst(self):
        traffic = BitcoinTrafficGenerator("test", CommandRunner(), "seed", "small", timing_profile="mainnet")
        samples = [traffic._next_block_interval() for _ in range(10000)]
        self.assertAlmostEqual(sum(samples)/len(samples), 600, delta=20)
        self.assertGreater(max(samples), 1200)
        traffic.miner = Mock()
        traffic.miner.cli.side_effect = ["hash", '{"height": 1, "size": 100, "weight": 400, "nTx": 1}']
        traffic._generate_block_safely()
        traffic.miner.send_many.assert_not_called()
        traffic.miner.generate_blocks.assert_called_once_with(1)


if __name__ == "__main__":
    unittest.main()
