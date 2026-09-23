#!/usr/bin/env python3
"""Collect independent lab runs sequentially for run-level model splits."""

import argparse
import subprocess
import sys
from pathlib import Path

ROTATING_BLOCK_PROFILES = ("small", "medium", "mainnet-like")


def block_profile_for(run_number: int, requested_profile: str) -> str:
    """Return a stable profile so resumed batches keep the original sequence."""
    if requested_profile != "mixed":
        return requested_profile
    return ROTATING_BLOCK_PROFILES[(run_number - 1) % len(ROTATING_BLOCK_PROFILES)]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Collect independent ML training captures.")
    parser.add_argument("count", type=int, help="Number of captures to run.")
    parser.add_argument("--duration", type=int, default=30, help="Minutes per capture.")
    parser.add_argument("--seed-prefix", default="ml-training")
    parser.add_argument(
        "--start-index",
        type=int,
        default=1,
        help="First numeric seed suffix. Use it to resume an interrupted batch.",
    )
    parser.add_argument(
        "--noise-profile",
        choices=("baseline", "background-heavy"),
        default="background-heavy",
    )
    parser.add_argument(
        "--block-profile",
        choices=("mixed", "small", "medium", "mainnet-like"),
        default="mixed",
    )
    args = parser.parse_args()
    if args.count <= 0:
        parser.error("count must be greater than zero")
    if args.duration <= 0:
        parser.error("--duration must be greater than zero")
    if args.start_index <= 0:
        parser.error("--start-index must be greater than zero")
    return args


def main() -> None:
    args = parse_args()
    runner = Path(__file__).with_name("run_simulation.py")
    for offset in range(args.count):
        run_number = args.start_index + offset
        seed = f"{args.seed_prefix}-{run_number:03d}"
        block_profile = block_profile_for(run_number, args.block_profile)
        print(
            f"[batch] capture {offset + 1}/{args.count}; "
            f"seed={seed}; block_profile={block_profile}",
            flush=True,
        )
        command = [
            sys.executable,
            str(runner),
            str(args.duration),
            "--connection-churn",
            "--block-profile",
            block_profile,
            "--seed",
            seed,
            "--noise-profile",
            args.noise_profile,
        ]
        try:
            subprocess.run(command, check=True)
        except subprocess.CalledProcessError as exception:
            print(
                f"[batch] stopped at seed={seed}; rerun with "
                f"--start-index {run_number}",
                file=sys.stderr,
            )
            raise SystemExit(exception.returncode) from None


if __name__ == "__main__":
    main()
