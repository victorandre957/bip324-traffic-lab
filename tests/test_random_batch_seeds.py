import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from scripts.run_training_captures import seed_plan, completed_seeds
from scripts.run_simulation import SimulationPaths, SimulationRunner


class RandomBatchSeedTest(unittest.TestCase):
    def test_explicit_pending_reconfiguration_preserves_seeds_and_settings_history(self):
        with tempfile.TemporaryDirectory() as directory:
            first = seed_plan(directory, "batch", [1, 2], {"duration": 60}, "old")
            second = seed_plan(directory, "batch", [1, 2], {"duration": 30}, "new", reconfigure=True)
            self.assertEqual([e["random_seed"] for e in first.values()],
                             [e["random_seed"] for e in second.values()])
            saved = json.loads((Path(directory) / "batch-seeds.json").read_text())["batches"]["batch"]
            self.assertEqual(saved["configuration_history"], [{"duration": 60}])
            self.assertEqual(saved["configuration"], {"duration": 30})

    def test_random_seeds_persist_and_count_can_increase(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch("scripts.run_training_captures.secrets.token_hex", side_effect=["a" * 32, "b" * 32]):
                first = seed_plan(root, "batch", range(1, 3), {"duration": 60}, "source")
            self.assertEqual(first["batch-001"]["random_seed"], "a" * 32)
            with patch("scripts.run_training_captures.secrets.token_hex", side_effect=AssertionError("must reuse")):
                self.assertEqual(seed_plan(root, "batch", range(1, 3), {"duration": 60}, "source"), first)
            with patch("scripts.run_training_captures.secrets.token_hex", return_value="c" * 32):
                extended = seed_plan(root, "batch", range(1, 4), {"duration": 60}, "source")
            self.assertEqual(extended["batch-001"], first["batch-001"])
            self.assertEqual(extended["batch-003"]["random_seed"], "c" * 32)
            self.assertEqual(len(json.loads((root / "batch-seeds.json").read_text())["batches"]["batch"]["positions"]), 3)

    def test_distinct_batches_get_distinct_seeds_even_on_collision(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch("scripts.run_training_captures.secrets.token_hex", side_effect=["a" * 32, "a" * 32, "b" * 32]):
                first = seed_plan(directory, "one", [1], {}, "source")
                second = seed_plan(directory, "two", [1], {}, "source")
            self.assertNotEqual(first["one-001"]["random_seed"], second["two-001"]["random_seed"])

    def test_configuration_change_or_corrupt_manifest_never_resets_seeds(self):
        with tempfile.TemporaryDirectory() as directory:
            seed_plan(directory, "batch", [1], {"duration": 60}, "source")
            path = Path(directory) / "batch-seeds.json"
            original = path.read_bytes()
            with self.assertRaisesRegex(ValueError, "configuration differs"):
                seed_plan(directory, "batch", [1], {"duration": 20}, "source")
            self.assertEqual(path.read_bytes(), original)
            path.write_text("incomplete")
            with self.assertRaises(ValueError):
                seed_plan(directory, "batch", [1], {}, "source")
            self.assertEqual(path.read_text(), "incomplete")

    def test_completed_legacy_run_keeps_original_seed_and_source(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            run = root / "run-old"
            run.mkdir()
            metadata = {"seed": "batch-001", "status": "finished", "source_signature": "old", "duration_minutes": 60}
            (run / "metadata.json").write_text(json.dumps(metadata))
            (run / "capture-quality.json").write_text('{"accepted":true}')
            for name in ("isp-capture.pcap", "ip-map.txt", "tcpdump-stats.log", "connection-events.jsonl"):
                (run / name).write_text("existing")
            with patch("scripts.run_training_captures.secrets.token_hex", side_effect=AssertionError("legacy")):
                plan = seed_plan(root, "batch", [1], {}, "new")
            entry = plan["batch-001"]
            self.assertEqual(entry["random_seed"], "batch-001")
            self.assertEqual(entry["source_signature"], "old")
            self.assertTrue(entry["legacy_accepted"])
            self.assertEqual(completed_seeds(root, {"batch-001": {"source_signature": "old", "duration_minutes": 60}}), {"batch-001"})
            self.assertEqual(json.loads((run / "metadata.json").read_text()), metadata)
            with self.assertRaisesRegex(ValueError, "accepted captures"):
                seed_plan(root, "batch", [1], {"duration": 30}, "new", reconfigure=True)

    def test_interrupted_random_run_can_recover_manifest_from_metadata(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            run = root / "run-failed"
            run.mkdir()
            (run / "metadata.json").write_text(json.dumps({"seed": "batch-001", "random_seed": "f" * 32,
                                                           "status": "failed", "source_signature": "old"}))
            (run / "capture-quality.json").write_text('{"accepted":false}')
            with patch("scripts.run_training_captures.secrets.token_hex", side_effect=AssertionError("must recover")):
                entry = seed_plan(root, "batch", [1], {}, "new")["batch-001"]
            self.assertEqual(entry["random_seed"], "f" * 32)
            self.assertEqual(entry["source_signature"], "new")

    def test_component_randomness_depends_on_actual_seed_not_readable_label(self):
        root = Path(__file__).resolve().parents[1]
        paths = SimulationPaths(root.parent, root, root / "unused", Path("warnet"))
        one = SimulationRunner(1, "test", paths, seed="label-001", random_seed="a" * 32)
        two = SimulationRunner(1, "test", paths, seed="label-002", random_seed="a" * 32)
        three = SimulationRunner(1, "test", paths, seed="label-001", random_seed="b" * 32)
        self.assertEqual(one._derive_seed("bitcoin-traffic"), two._derive_seed("bitcoin-traffic"))
        self.assertNotEqual(one._derive_seed("bitcoin-traffic"), three._derive_seed("bitcoin-traffic"))


from scripts.run_training_captures import block_profile_for

class TrainingBatchTest(unittest.TestCase):
    def test_mixed_profile_rotation_is_stable_when_resumed(self) -> None:
        self.assertEqual(block_profile_for(1, "mixed"), "small")
        self.assertEqual(block_profile_for(2, "mixed"), "medium")
        self.assertEqual(block_profile_for(3, "mixed"), "mainnet-like")
        self.assertEqual(block_profile_for(4, "mixed"), "small")

    def test_explicit_profile_does_not_rotate(self) -> None:
        self.assertEqual(block_profile_for(20, "mainnet-like"), "mainnet-like")

