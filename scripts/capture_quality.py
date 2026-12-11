"""Compatibility entry point; implementation: bip324_traffic_lab.capture_quality."""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from bip324_traffic_lab import capture_quality as _implementation

sys.modules[__name__] = _implementation
