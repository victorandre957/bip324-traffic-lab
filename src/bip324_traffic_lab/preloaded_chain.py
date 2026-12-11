"""Local chain import and explicitly controlled late historical-block requests.

No wallet, addrman, settings or live LevelDB directory is cloned. Raw blocks are
validated through local RPC before the warm nodes establish P2P connections.
Historical re-fetches are coverage traffic, not ordinary new-tip propagation.
"""

import hashlib
import json
import random
import re
import subprocess
import time
from datetime import datetime


class ChainPreparationError(RuntimeError):
    pass


def export_chain(node, height):
    return (
        node.exec(
            "sh",
            "-c",
            'set -eu; i=1; while [ "$i" -le "$1" ]; do '
            'hash=$(bitcoin-cli getblockhash "$i"); bitcoin-cli getblock "$hash" 0; '
            "i=$((i + 1)); done",
            "lab-export",
            str(height),
        )
        + "\n"
    )


def import_chain(node, raw_blocks):
    """One kubectl stream; never send the chain through Bitcoin P2P."""
    try:
        # Linux limits each exec argument to roughly 128 KiB. Even a modest
        # block can exceed that after hex encoding. printf is a shell builtin;
        # feed bitcoin-cli -stdin, never put the block in the child argv.
        node.exec_input(
            "sh",
            "-c",
            "set -eu; while IFS= read -r block; do "
            "result=$(printf '%s\\n' \"$block\" | bitcoin-cli -stdin submitblock); "
            'if [ -n "$result" ]; then echo "submitblock rejected: $result" >&2; exit 1; fi; '
            "done",
            input_text=raw_blocks,
        )
    except subprocess.CalledProcessError as error:
        detail = (error.stderr or error.stdout or str(error)).strip()
        raise ChainPreparationError(
            f"{node.pod_name}: local block import failed "
            f"(exit {error.returncode}): {detail[-2000:]}"
        ) from error
    except subprocess.TimeoutExpired as error:
        raise ChainPreparationError(f"{node.pod_name}: local block import timed out") from error


class PreloadedChain:
    def __init__(
        self,
        nodes,
        miner,
        warm_nodes,
        funding_outputs,
        profile,
        seed,
        artifact_dir=None,
        late_blocks=False,
    ):
        self.nodes, self.miner, self.warm_nodes = nodes, miner, warm_nodes
        self.funding_outputs, self.profile = funding_outputs, profile
        self.rng = random.Random(seed + ":chain-bootstrap")
        self.artifact_dir, self.late_blocks = artifact_dir, late_blocks
        self.history = []
        self.metadata = {
            "method": "raw blocks imported by local submitblock RPC before peering",
            "cloned_wallets": False,
            "warm_nodes": [n.pod_name for n in warm_nodes],
            "cold_nodes": [n.pod_name for n in nodes if n not in warm_nodes],
            "states_before_peering": {},
        }

    def prepare(self):
        if any(node.peer_info() for node in self.nodes):
            raise ChainPreparationError(
                "Chain preload requires isolated nodes, before any P2P edge"
            )
        if any(node.block_count() != 0 for node in self.nodes):
            raise ChainPreparationError("Chain preload refuses nonempty datadirs")
        self.miner.generate_blocks(120)
        # Everyone gets independent funding confirmed before measurement, including
        # nodes that will later join from genesis. Their wallets/keys stay separate.
        for node in self.nodes:
            self.miner.send_many({a: 0.05 for a in node.new_addresses(self.funding_outputs)})
        self.miner.generate_blocks(1)
        if self.late_blocks:
            addresses = self.miner.new_addresses(self.profile.outputs_per_transaction)
            for _ in range(40):
                for _ in range(self.rng.randint(1, min(8, self.profile.transactions_per_block))):
                    count = self.rng.randint(max(1, len(addresses) // 4), len(addresses))
                    self.miner.send_many(
                        {a: self.profile.output_amount for a in self.rng.sample(addresses, count)}
                    )
                self.miner.generate_blocks(1)
                block_hash = self.miner.cli("getbestblockhash")
                block = json.loads(self.miner.cli("getblock", block_hash, "1"))
                self.history.append(
                    {
                        "hash": block_hash,
                        "height": block["height"],
                        "size": block["size"],
                        "transactions": block["nTx"],
                    }
                )
            # 288 recent blocks are protected; small regtest files (-fastprune)
            # let the receiver prune these historical bodies while keeping its tip.
            self.miner.generate_blocks(800 - self.miner.block_count())
        height = self.miner.block_count()
        tip = self.miner.cli("getbestblockhash")
        raw = export_chain(self.miner, height)
        if len(raw.splitlines()) != height:
            raise ChainPreparationError("Incomplete raw-block bootstrap export")
        self.metadata.update(
            height=height,
            tip=tip,
            raw_blocks_sha256=hashlib.sha256(raw.encode()).hexdigest(),
        )
        if self.artifact_dir:
            (self.artifact_dir / "chain-bootstrap.jsonl").write_text(raw)
        for node in self.warm_nodes:
            if node is not self.miner:
                import_chain(node, raw)
            state = json.loads(node.cli("getblockchaininfo"))
            if (
                state["blocks"] != height
                or state["bestblockhash"] != tip
                or state["headers"] != height
                or state["initialblockdownload"]
            ):
                raise ChainPreparationError(f"{node.pod_name}: warm chain is not ready: {state}")
            self.metadata["states_before_peering"][node.pod_name] = {
                k: state[k] for k in ("blocks", "headers", "bestblockhash", "initialblockdownload")
            }
        if self.artifact_dir:
            (self.artifact_dir / "chain-bootstrap.json").write_text(
                json.dumps(self.metadata, indent=2)
            )


class SteadyStateCoverage:
    """Re-fetch already validated/pruned blocks over long-established v2 peers."""

    def __init__(self, receiver, sources, history, seed, artifact_dir=None):
        self.receiver, self.sources, self.history = receiver, sources, list(history)
        self.rng = random.Random(seed + ":steady-state-coverage")
        self.artifact_dir = artifact_dir
        self.events = []
        self.schedule = []
        self.expected = 0
        self.activity_profile = "legacy"

    def _record(self, event):
        self.events.append(event)
        if self.artifact_dir:
            with (self.artifact_dir / "full-block-events.jsonl").open("a") as stream:
                stream.write(json.dumps(event) + "\n")

    def prepare(self):
        state = json.loads(self.receiver.cli("getblockchaininfo"))
        if not state["pruned"] or state["initialblockdownload"]:
            raise ChainPreparationError(
                "Historical coverage needs a synced manually pruned receiver"
            )
        self.receiver.cli("pruneblockchain", "500")
        available = []
        for block in self.history:
            try:
                self.receiver.cli("getblock", block["hash"], "0")
            except subprocess.CalledProcessError as error:
                if "pruned data" not in (error.stderr or error.stdout or ""):
                    raise
                available.append(block)
        if len(available) < 32:
            raise ChainPreparationError(
                f"Only {len(available)} historical bodies actually pruned; need 32"
            )
        self.rng.shuffle(available)
        self.history = available

    def _peer(self, source, minimum_age):
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            for peer in self.receiver.peer_info():
                host = str(peer.get("addr", "")).rsplit(":", 1)[0]
                if (
                    host == source.pod_ip()
                    and peer.get("transport_protocol_type") == "v2"
                    and time.time() - peer.get("conntime", time.time()) >= minimum_age
                ):
                    return peer
            time.sleep(1)
        raise ChainPreparationError(
            f"No mature v2 peer from {self.receiver.pod_name} to {source.pod_name}"
        )

    def fetch(self, block, source, phase="measurement", minimum_age=120):
        peer = self._peer(source, minimum_age)
        before = json.loads(self.receiver.cli("getblockchaininfo"))
        if before["initialblockdownload"]:
            raise ChainPreparationError("Receiver entered IBD before historical fetch")
        timestamp = time.time()
        event = {
            "timestamp": timestamp,
            "phase": phase,
            "action": "requested",
            **block,
            "source": source.pod_name,
            "receiver": self.receiver.pod_name,
            "peer_id": peer["id"],
            "transport": "v2",
            "connection_age_seconds": timestamp - peer["conntime"],
            "initialblockdownload": False,
            "purpose": "historical full-block coverage, not new-tip relay",
        }
        self.receiver.cli("getblockfrompeer", block["hash"], str(peer["id"]))
        self._record(event)
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            try:
                received = json.loads(self.receiver.cli("getblock", block["hash"], "1"))
                break
            except subprocess.CalledProcessError as error:
                if "pruned data" not in (error.stderr or error.stdout or ""):
                    raise
            time.sleep(0.25)
        else:
            raise ChainPreparationError(
                "Historical block was requested but not received within 30 seconds"
            )
        after = next((p for p in self.receiver.peer_info() if p["id"] == peer["id"]), {})
        before_bytes = peer.get("bytesrecv_per_msg", {}).get("block", 0)
        delta = after.get("bytesrecv_per_msg", {}).get("block", 0) - before_bytes
        if received["hash"] != block["hash"] or delta <= 0:
            raise ChainPreparationError("No full block message confirmed on the requested peer")
        self._record(
            {
                **event,
                "timestamp": time.time(),
                "action": "received",
                "block_message_bytes": delta,
            }
        )

    def preflight(self):
        # Prove the actual Core RPC, peer transport and full-block response work
        # before committing to a long capture. This consumes one historical body.
        self.fetch(self.history.pop(), self.sources[0], phase="preflight", minimum_age=0)

    def begin(self, started, deadline):
        duration = deadline - started
        self.expected = min(30, max(3, int(round(duration / 60))))
        if len(self.history) < self.expected:
            raise ChainPreparationError(
                "Not enough distinct pruned bodies for the planned coverage"
            )
        self.schedule = []
        if self.activity_profile == "varied-v1":
            self.expected = self.rng.randint(max(3, int(self.expected * 0.7)), self.expected)
            # Retain the existing per-third coverage contract without regular slots.
            # Other streams never wait for or pause around these requests.
            times = [
                self.rng.uniform(
                    max(120, third * duration / 3),
                    min(duration - 15, (third + 1) * duration / 3),
                )
                for third in range(3)
            ]
            times += [self.rng.uniform(120, duration - 15) for _ in range(self.expected - 3)]
            for offset in times:
                self.schedule.append(
                    (
                        started + offset,
                        self.history.pop(),
                        self.rng.choice(self.sources),
                    )
                )
            self.schedule.sort(key=lambda event: event[0])
            return
        for index in range(self.expected):
            fraction = 0.1 + 0.8 * (index + self.rng.uniform(0.15, 0.85)) / self.expected
            self.schedule.append(
                (
                    started + duration * fraction,
                    self.history.pop(),
                    self.rng.choice(self.sources),
                )
            )

    def tick(self, now):
        if self.schedule and now >= self.schedule[0][0]:
            _, block, source = self.schedule.pop(0)
            self.fetch(block, source)

    def quality_errors(self, started, ended):
        received = [
            e
            for e in self.events
            if e["action"] == "received"
            and e["phase"] == "measurement"
            and started <= e["timestamp"] <= ended
        ]
        errors = []
        if not self.expected or len(received) != self.expected:
            errors.append(
                f"Historical full-block coverage incomplete: {len(received)}/{self.expected}"
            )
        for third in range(3):
            if not any(
                started + (ended - started) * third / 3
                <= e["timestamp"]
                < started + (ended - started) * (third + 1) / 3
                for e in received
            ):
                errors.append(f"No late full block confirmed in measurement third {third + 1}")
        return errors

    def metadata(self):
        return {
            "enabled": True,
            "activity_profile": self.activity_profile,
            "receiver": self.receiver.pod_name,
            "sources": [n.pod_name for n in self.sources],
            "minimum_peer_age_seconds": 120,
            "planned_measurement_requests": self.expected,
            "received_measurement_blocks": sum(
                e["action"] == "received" and e["phase"] == "measurement" for e in self.events
            ),
            "method": "manually pruned historical bodies fetched with getblockfrompeer",
            "note": "Controlled class coverage, not an estimate of normal mainnet block-request frequency.",
        }


def observed_activity_coverage(run_dir, started, ended):
    """Check actual received messages in Core logs; RPC success alone is insufficient."""
    counts = [{kind: 0 for kind in ("inv", "getdata", "tx", "block")} for _ in range(3)]
    pattern = re.compile(r"(\d{4}-\d{2}-\d{2}T\S+Z).*?\[net\].*?received: (inv|getdata|tx|block) ")
    for path in run_dir.glob("tank-*-debug.log"):
        with path.open(errors="replace") as stream:
            for line in stream:
                match = pattern.search(line)
                if not match:
                    continue
                timestamp = datetime.fromisoformat(match[1].replace("Z", "+00:00")).timestamp()
                if started <= timestamp < ended:
                    third = min(2, int(3 * (timestamp - started) / (ended - started)))
                    counts[third][match[2]] += 1
    errors = [
        f"No received {kind} message in measurement third {i + 1}"
        for i, values in enumerate(counts)
        for kind, count in values.items()
        if not count
    ]
    return {
        "received_messages_by_third": counts,
        "errors": errors,
        "policy": "Aggregate log observations, not independent event counts or model inputs.",
    }
