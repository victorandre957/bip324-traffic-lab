import importlib.util
import sys
import types
import unittest
from pathlib import Path

from scripts.run_simulation import SimulationRunner


class NoiseProfileTest(unittest.TestCase):
    def test_runner_profiles_keep_bitcoin_topology_unchanged(self) -> None:
        self.assertEqual(
            SimulationRunner.noise_profiles["background-heavy"],
            {"http_clients": 4, "https_clients": 16, "obfs4_shaped_clients": 2},
        )

    def test_helm_release_receives_background_heavy_counts(self) -> None:
        warnet_module = types.ModuleType("warnet")
        process_module = types.ModuleType("warnet.process")
        process_module.run_command = lambda command: None
        sys.modules.setdefault("warnet", warnet_module)
        sys.modules.setdefault("warnet.process", process_module)
        plugin_path = Path(__file__).resolve().parents[1] / "plugins/noise-generator/plugin.py"
        spec = importlib.util.spec_from_file_location("noise_generator_plugin", plugin_path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)

        release = module.HelmRelease("noise-generator", Path("chart"), "default", "noise-1")
        command = release.install_command("seed-1", "background-heavy")
        self.assertIn("--set client.count=4", command)
        self.assertIn("--set httpsClient.count=16", command)
        self.assertIn("--set obfs4Client.count=2", command)


if __name__ == "__main__":
    unittest.main()
