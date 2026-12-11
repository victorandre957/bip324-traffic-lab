import tempfile
import unittest
from pathlib import Path

from bip324_traffic_lab.provenance import source_files
from bip324_traffic_lab.simulation import source_signature


class ProvenanceTest(unittest.TestCase):
    def test_install_metadata_and_bytecode_do_not_change_capture_source_identity(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "src/package/controller.py"
            source.parent.mkdir(parents=True)
            source.write_text("setting = 1\n")
            original = source_signature(root)
            for name in ("src/package.egg-info/PKG-INFO", "src/package/__pycache__/a.pyc"):
                generated = root / name
                generated.parent.mkdir(parents=True, exist_ok=True)
                generated.write_text("generated output")
            self.assertEqual(source_files(root), [source])
            self.assertEqual(source_signature(root), original)
            source.write_text("setting = 2\n")
            self.assertNotEqual(source_signature(root), original)
