#!/usr/bin/env python3
"""Collect independent captures in resumable local or unattended sessions."""

import argparse
import fcntl
import json
import os
from pathlib import Path
import secrets
import signal
import subprocess
import sys
import time
import tempfile

from .simulation import source_signature

ROTATING_BLOCK_PROFILES = ("small", "medium", "mainnet-like")


def block_profile_for(run_number: int, requested_profile: str) -> str:
    if requested_profile != "mixed":
        return requested_profile
    return ROTATING_BLOCK_PROFILES[(run_number - 1) % len(ROTATING_BLOCK_PROFILES)]


def artifacts_present(folder, configuration):
    required = [
        "isp-capture.pcap",
        "ip-map.txt",
        "tcpdump-stats.log",
        "connection-events.jsonl",
    ]
    if configuration.get("node_start_profile") == "mixed":
        required += ["chain-bootstrap.json", "chain-bootstrap.jsonl"]
    if configuration.get("steady_state_coverage"):
        required += [
            "full-block-events.jsonl",
            "transaction-events.jsonl",
            "activity-coverage.json",
        ]
    return all((folder / name).is_file() and (folder / name).stat().st_size for name in required)


def seed_plan(results_root, prefix, indices, configuration, signature, reconfigure=False):
    """Persist OS-random 128-bit seeds before launching any simulation.

    Friendly labels retain compatibility with prepare-accepted --seed-prefix.
    Existing complete runs keep their actual seed and source provenance. Pending
    runs keep their random seed across retries, including recovery from metadata.
    """
    root = Path(results_root)
    root.mkdir(parents=True, exist_ok=True)
    path = root / "batch-seeds.json"
    with (root / ".batch-seeds.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        manifest = json.loads(path.read_text()) if path.exists() else {"version": 1, "batches": {}}
        if manifest.get("version") != 1 or not isinstance(manifest.get("batches"), dict):
            raise ValueError(f"Invalid seed manifest; preserve and inspect {path}")
        batch = manifest["batches"].setdefault(
            prefix, {"configuration": configuration, "positions": {}}
        )
        existing = {}
        for metadata in sorted(root.glob("run-*/metadata.json")):
            try:
                row = json.loads(metadata.read_text())
                quality = json.loads(metadata.with_name("capture-quality.json").read_text())
            except (OSError, ValueError):
                continue
            complete = (
                row.get("status") == "finished"
                and quality.get("accepted")
                and artifacts_present(metadata.parent, row.get("batch_configuration", {}))
            )
            label = row.get("seed")
            if label not in existing or complete:
                existing[label] = (row, complete)
        if batch["configuration"] != configuration:
            if not reconfigure:
                raise ValueError(
                    "Saved batch configuration differs; use a new prefix or --reconfigure-pending"
                )
            if any(
                complete and str(label).startswith(prefix + "-")
                for label, (_, complete) in existing.items()
            ):
                raise ValueError(
                    "Cannot reconfigure a batch with accepted captures; use a new prefix"
                )
            batch.setdefault("configuration_history", []).append(batch["configuration"])
            batch["configuration"] = configuration
        used = {
            v["random_seed"] for b in manifest["batches"].values() for v in b["positions"].values()
        }
        result = {}
        for index in indices:
            label = f"{prefix}-{index:03d}"
            previous, complete = existing.get(label, ({}, False))
            if complete:
                for argument, metadata_key in (
                    ("duration", "duration_minutes"),
                    ("dataset_purpose", "dataset_purpose"),
                    ("p2p_port_mode", "p2p_port_mode"),
                ):
                    if (
                        argument in configuration
                        and previous.get(metadata_key) != configuration[argument]
                    ):
                        raise ValueError(f"Accepted run {label} has a different configuration")
                for key in (
                    "block_profile",
                    "noise_profile",
                    "timing_profile",
                    "bitcoin_image",
                    "coverage_profile",
                    "node_start_profile",
                    "steady_state_coverage",
                    "network_profile",
                    "activity_profile",
                ):
                    if key in configuration:
                        requested = (
                            block_profile_for(index, configuration[key])
                            if key == "block_profile"
                            else configuration[key]
                        )
                        if previous.get("batch_configuration", {}).get(key) != requested:
                            raise ValueError(f"Accepted run {label} has a different configuration")
            entry = batch["positions"].get(str(index))
            if entry is None:
                actual = previous.get("random_seed") or (previous.get("seed") if complete else None)
                if actual is None:
                    actual = secrets.token_hex(16)
                    while actual in used:
                        actual = secrets.token_hex(16)
                used.add(actual)
                entry = {
                    "run_label": label,
                    "random_seed": actual,
                    "legacy_accepted": complete and "random_seed" not in previous,
                }
                batch["positions"][str(index)] = entry
            if entry.get("legacy_accepted") and not complete:
                actual = secrets.token_hex(16)
                while actual in used:
                    actual = secrets.token_hex(16)
                used.add(actual)
                entry.update(random_seed=actual, legacy_accepted=False)
            if (
                entry["run_label"] != label
                or not isinstance(entry["random_seed"], str)
                or not entry["random_seed"]
            ):
                raise ValueError("Invalid saved seed entry; refusing to replace it")
            entry["source_signature"] = (
                previous.get("source_signature", signature) if complete else signature
            )
            result[label] = dict(entry)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", dir=root, prefix=".batch-seeds-", delete=False
            ) as stream:
                temporary = Path(stream.name)
                json.dump(manifest, stream, indent=2, sort_keys=True)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
            directory_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        return result


def completed_seeds(results_root, expected):
    """Only accepted captures with this exact configuration can satisfy a batch."""
    complete = set()
    for path in Path(results_root).glob("run-*/metadata.json"):
        try:
            metadata = json.loads(path.read_text())
            quality = json.loads(path.with_name("capture-quality.json").read_text())
        except (OSError, ValueError):
            continue
        seed = metadata.get("seed")
        if (
            seed not in expected
            or metadata.get("status") != "finished"
            or not quality.get("accepted")
        ):
            continue
        if not artifacts_present(path.parent, expected[seed].get("batch_configuration", {})):
            continue
        if any(metadata.get(key) != value for key, value in expected[seed].items()):
            raise ValueError(
                f"Accepted seed {seed} has a different configuration; use a new seed prefix"
            )
        complete.add(seed)
    return complete


def can_start_capture(remaining_seconds, duration_minutes, reserve_minutes):
    return remaining_seconds >= (duration_minutes + reserve_minutes) * 60


def stop_process_group(process, grace_seconds):
    if process.poll() is not None:
        return
    try:
        os.killpg(process.pid, signal.SIGINT)
    except ProcessLookupError:
        return
    try:
        process.wait(timeout=grace_seconds)
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        process.wait()


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "count",
        type=int,
        help="Number of seed positions, including already accepted runs.",
    )
    parser.add_argument(
        "--duration", type=int, default=20, help="Minutes of measurement per capture."
    )
    parser.add_argument("--seed-prefix", default="ml-v2")
    parser.add_argument("--start-index", type=int, default=1)
    parser.add_argument(
        "--noise-profile",
        choices=("baseline", "background-heavy"),
        default="background-heavy",
    )
    parser.add_argument(
        "--block-profile", choices=("mixed", *ROTATING_BLOCK_PROFILES), default="mixed"
    )
    parser.add_argument(
        "--timing-profile",
        choices=("accelerated", "spaced", "mainnet"),
        default="accelerated",
    )
    parser.add_argument("--activity-profile", choices=("legacy", "varied-v1"), default="legacy")
    parser.add_argument(
        "--network-profile", choices=("legacy", "shared-delay-v1"), default="legacy"
    )
    parser.add_argument(
        "--reconfigure-pending",
        action="store_true",
        help="Change saved settings only if the batch has no accepted captures; keep seeds.",
    )
    parser.add_argument(
        "--coverage-profile",
        action="store_true",
        help="Join lagging v2 nodes during capture for full-block examples.",
    )
    parser.add_argument("--node-start-profile", choices=("fresh", "mixed"), default="fresh")
    parser.add_argument(
        "--steady-state-coverage",
        action="store_true",
        help="Fetch historical full blocks over mature peers throughout measurement.",
    )
    parser.add_argument("--bitcoin-image", default="bip324-traffic-lab-bitcoin:31.99.0-baseline")
    parser.add_argument(
        "--dataset-purpose",
        choices=("training", "validation-only", "diagnostic"),
        default="training",
    )
    parser.add_argument("--p2p-port-mode", choices=("fixed", "randomized"), default="fixed")
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path(__file__).resolve().parents[2] / "results",
    )
    parser.add_argument(
        "--max-wall-minutes",
        type=float,
        default=60,
        help="Total session limit in minutes; 0 runs until all captures are accepted (for a VM).",
    )
    parser.add_argument(
        "--overhead-reserve-minutes",
        type=float,
        default=10,
        help="Admission estimate for startup and cleanup; hard timeout still applies.",
    )
    parser.add_argument(
        "--shutdown-grace-seconds",
        type=float,
        default=90,
        help="Reserved inside the wall-time limit for graceful collection and cleanup.",
    )
    args = parser.parse_args()
    if args.steady_state_coverage and (args.node_start_profile != "mixed" or args.duration < 10):
        parser.error(
            "steady-state coverage requires --node-start-profile mixed and --duration >= 10"
        )
    if args.p2p_port_mode == "randomized" and args.dataset_purpose != "validation-only":
        parser.error("randomized ports require --dataset-purpose validation-only")
    if args.count <= 0 or args.duration <= 0 or args.start_index <= 0:
        parser.error("count, duration and start-index must be positive")
    if args.max_wall_minutes < 0:
        parser.error("max-wall-minutes must be nonnegative (0 means unlimited)")
    if args.overhead_reserve_minutes <= 0 or args.shutdown_grace_seconds <= 0:
        parser.error("reserve and grace must be positive")
    if args.max_wall_minutes:
        if args.shutdown_grace_seconds >= args.max_wall_minutes * 60:
            parser.error("shutdown grace must fit within the session")
        if not can_start_capture(
            args.max_wall_minutes * 60, args.duration, args.overhead_reserve_minutes
        ):
            parser.error("duration plus overhead reserve must fit within max-wall-minutes")
    return args


def main():
    args = parse_args()
    started = time.monotonic()
    deadline = started + args.max_wall_minutes * 60 if args.max_wall_minutes else None
    lab = Path(__file__).resolve().parents[2]
    args.output_dir.mkdir(parents=True, exist_ok=True)
    configuration = {
        name: getattr(args, name)
        for name in (
            "duration",
            "dataset_purpose",
            "p2p_port_mode",
            "block_profile",
            "noise_profile",
            "timing_profile",
            "bitcoin_image",
            "coverage_profile",
            "node_start_profile",
            "steady_state_coverage",
        )
    }
    if getattr(args, "activity_profile", "legacy") != "legacy":
        configuration["activity_profile"] = args.activity_profile
    if getattr(args, "network_profile", "legacy") != "legacy":
        configuration["network_profile"] = args.network_profile
    indices = range(args.start_index, args.start_index + args.count)
    plan = seed_plan(
        args.output_dir,
        args.seed_prefix,
        indices,
        configuration,
        source_signature(lab),
        reconfigure=getattr(args, "reconfigure_pending", False),
    )
    print(
        f"[batch] saved random seeds: {args.output_dir / 'batch-seeds.json'}",
        flush=True,
    )
    expected = {}
    for index in range(args.start_index, args.start_index + args.count):
        seed = f"{args.seed_prefix}-{index:03d}"
        expected[seed] = {
            "duration_minutes": args.duration,
            "experiment_version": 2,
            "dataset_purpose": args.dataset_purpose,
            "p2p_port_mode": args.p2p_port_mode,
            "source_signature": plan[seed]["source_signature"],
            "batch_configuration": {
                "block_profile": block_profile_for(index, args.block_profile),
                "noise_profile": args.noise_profile,
                "timing_profile": args.timing_profile,
                "bitcoin_image": args.bitcoin_image,
                "coverage_profile": args.coverage_profile,
                "node_start_profile": args.node_start_profile,
                "steady_state_coverage": args.steady_state_coverage,
            },
        }
        if not plan[seed]["legacy_accepted"]:
            expected[seed]["random_seed"] = plan[seed]["random_seed"]
        if getattr(args, "activity_profile", "legacy") != "legacy":
            expected[seed]["batch_configuration"]["activity_profile"] = args.activity_profile
        if getattr(args, "network_profile", "legacy") != "legacy":
            expected[seed]["batch_configuration"]["network_profile"] = args.network_profile
    accepted = completed_seeds(args.output_dir, expected)
    session_limit = f"{args.max_wall_minutes:g} min" if deadline is not None else "unlimited"
    print(
        f"[batch] {len(accepted)}/{args.count} seeds already accepted; session limit {session_limit}",
        flush=True,
    )
    for seed, config in expected.items():
        if seed in accepted:
            continue
        remaining = deadline - time.monotonic() if deadline is not None else None
        if remaining is not None and not can_start_capture(
            remaining, args.duration, args.overhead_reserve_minutes
        ):
            print(
                f"[batch] stopping before next capture; next seed={seed}. Repeat the same command to resume.",
                flush=True,
            )
            return
        settings = config["batch_configuration"]
        command = [
            sys.executable,
            str(lab / "scripts/run_simulation.py"),
            str(args.duration),
            "--connection-churn",
            "--block-profile",
            settings["block_profile"],
            "--seed",
            seed,
            "--random-seed",
            plan[seed]["random_seed"],
            "--noise-profile",
            args.noise_profile,
            "--timing-profile",
            args.timing_profile,
            "--bitcoin-image",
            args.bitcoin_image,
            "--output-dir",
            str(args.output_dir),
            "--dataset-purpose",
            args.dataset_purpose,
            "--p2p-port-mode",
            args.p2p_port_mode,
        ]
        command += ["--node-start-profile", args.node_start_profile]
        if getattr(args, "activity_profile", "legacy") != "legacy":
            command += ["--activity-profile", args.activity_profile]
        if getattr(args, "network_profile", "legacy") != "legacy":
            command += ["--network-profile", args.network_profile]
        if args.steady_state_coverage:
            command.append("--steady-state-coverage")
        if args.coverage_profile:
            command.append("--coverage-profile")
        remaining_text = (
            f"{remaining/60:.1f} min remain" if remaining is not None else "unlimited session"
        )
        print(
            f"[batch] run={seed}; random_seed={plan[seed]['random_seed']}; "
            f"profile={settings['block_profile']}; {remaining_text}",
            flush=True,
        )
        process = subprocess.Popen(command, start_new_session=True)
        try:
            timeout = (
                max(0.1, deadline - time.monotonic() - args.shutdown_grace_seconds)
                if deadline is not None
                else None
            )
            returncode = process.wait(timeout=timeout)
        except (subprocess.TimeoutExpired, KeyboardInterrupt):
            grace = (
                max(0.1, min(args.shutdown_grace_seconds, deadline - time.monotonic()))
                if deadline is not None
                else args.shutdown_grace_seconds
            )
            stop_process_group(process, grace)
            print(
                f"[batch] interrupted seed={seed}; inspect capture-quality.json before resuming.",
                flush=True,
            )
            raise SystemExit(2)
        if returncode:
            print(
                f"[batch] failed seed={seed}; stopping. Fix the failure and repeat the same command.",
                flush=True,
            )
            raise SystemExit(returncode)
        accepted = completed_seeds(args.output_dir, expected)
        if seed not in accepted:
            raise SystemExit(
                f"Runner exited successfully but seed={seed} has no accepted artifacts"
            )
    print(f"[batch] all {args.count} seeds accepted", flush=True)


if __name__ == "__main__":
    main()
