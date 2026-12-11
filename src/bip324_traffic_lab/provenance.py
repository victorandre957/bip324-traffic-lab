"""Stable source inventory, excluding installation metadata and generated caches."""

from pathlib import Path


def source_files(root: Path) -> list[Path]:
    files = [root / name for name in ("network.yaml", "node-defaults.yaml", "pyproject.toml")]
    for folder in ("src", "scripts", "deploy", "docker"):
        for path in (root / folder).rglob("*"):
            if not path.is_file():
                continue
            if any(part == "__pycache__" or part.endswith(".egg-info") for part in path.parts):
                continue
            if path.suffix in {".pyc", ".pyo"}:
                continue
            files.append(path)
    return sorted(path for path in files if path.is_file())
