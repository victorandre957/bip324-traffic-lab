#!/usr/bin/env python3
"""Build an exact committed Bitcoin revision without switching the user's checkout."""

import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tempfile


def main():
    lab = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--ref",
        required=True,
        help="Local Bitcoin Git ref; uncommitted changes are excluded.",
    )
    parser.add_argument(
        "--tag",
        required=True,
        help="Image tag must start with a Core-like version for Warnet.",
    )
    parser.add_argument("--jobs", type=int, default=4)
    args = parser.parse_args()
    if args.jobs < 1 or args.ref.startswith("-"):
        parser.error("jobs must be positive and ref must be a Git revision")
    bitcoin = lab.parent / "bitcoin"
    revision = subprocess.check_output(
        ["git", "-C", str(bitcoin), "rev-parse", "--verify", args.ref + "^{commit}"],
        text=True,
    ).strip()
    with tempfile.TemporaryDirectory(prefix="bip324-build-") as temporary:
        context = Path(temporary)
        source = context / "source.tar"
        subprocess.run(
            [
                "git",
                "-C",
                str(bitcoin),
                "archive",
                "--format=tar",
                f"--output={source}",
                revision,
            ],
            check=True,
        )
        manifest = {
            "source_ref": args.ref,
            "source_commit": revision,
            "source_archive_sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
            "uncommitted_changes_included": False,
            "image_tag": args.tag,
            "build_jobs": args.jobs,
        }
        (context / "build-manifest.json").write_text(json.dumps(manifest, indent=2))
        shutil.copy2(lab / "docker/bitcoin/Dockerfile.source", context / "Dockerfile")
        shutil.copy2(lab / "docker/bitcoin/entrypoint.sh", context / "entrypoint.sh")
        subprocess.run(
            [
                "docker",
                "build",
                "--build-arg",
                f"BUILD_JOBS={args.jobs}",
                "--build-arg",
                f"SOURCE_REVISION={revision}",
                "-t",
                args.tag,
                str(context),
            ],
            check=True,
        )
        subprocess.run(["docker", "run", "--rm", args.tag, "bitcoind", "--version"], check=True)
        print(json.dumps(manifest, indent=2))


if __name__ == "__main__":
    main()
