import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from scripts.run_simulation import SimulationPaths, SimulationRunner


class DeploymentConfigTest(unittest.TestCase):
    def test_randomized_case_freezes_config_without_changing_repo(self):
        lab = Path(__file__).resolve().parents[1]
        original = (lab / "node-defaults.yaml").read_text()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            paths = SimulationPaths(lab.parent, lab, root, Path("warnet"))
            runner = SimulationRunner(20, "isolated-test", paths, seed="pair",
                                     bitcoin_image="test/bitcoin:31.99.0-randomize",
                                     p2p_port_mode="randomized", dataset_purpose="validation-only")
            runner._run_directory = root
            runner.commands = Mock()
            runner._deploy_network()
            config = (root / "deployment/node-defaults.yaml").read_text()
            self.assertIn('repository: "test/bitcoin"', config)
            self.assertIn('tag: "31.99.0-randomize"', config)
            self.assertIn("  port=0\n", config)
            self.assertNotIn("v2transportdecoypackets", config)
            self.assertIn("--namespace", runner.commands.run.call_args.args)
            self.assertIn("isolated-test", runner.commands.run.call_args.args)
            runner._write_metadata("created")
            metadata = json.loads((root / "metadata.json").read_text())
            self.assertEqual(metadata["dataset_purpose"], "validation-only")
            self.assertEqual(metadata["p2p_port_mode"], "randomized")
            self.assertTrue((root / "source-sha256.json").is_file())
        self.assertEqual((lab / "node-defaults.yaml").read_text(), original)


if __name__ == "__main__":
    unittest.main()
