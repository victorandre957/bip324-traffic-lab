"""Bitcoin workload: node preparation, peer churn, payments and mining."""

from __future__ import annotations
import json
import random
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path
from .config import (
    NodeTrafficProfile,
    BlockLoadProfile,
    ConnectionLifetimeProfile,
    ActiveConnection,
)
from .node import BitcoinNode
from .process import CommandRunner
from .errors import UserFacingError
from .variable_activity import VariableActivity
from .preloaded_chain import PreloadedChain, SteadyStateCoverage, ChainPreparationError


class BitcoinTrafficGenerator:
    miner_name = "tank-0001"
    initial_node_names = ("tank-0001", "tank-0002", "tank-0003")
    delayed_node_names = ("tank-0004", "tank-0005")
    node_names = initial_node_names + delayed_node_names
    traffic_profiles = {
        "tank-0001": NodeTrafficProfile("miner", 0.15, (1, 2), 0.00005, 0.00015),
        "tank-0002": NodeTrafficProfile("heavy_sender", 0.95, (4, 8, 12, 16), 0.00010, 0.00080),
        "tank-0003": NodeTrafficProfile("light_sender", 0.45, (1, 2, 4), 0.00005, 0.00030),
        "tank-0004": NodeTrafficProfile(
            "delayed_bursty_sender", 0.80, (8, 12, 20), 0.00010, 0.00100
        ),
        "tank-0005": NodeTrafficProfile("delayed_quiet_peer", 0.20, (1, 2), 0.00003, 0.00012),
    }
    block_load_profiles = {
        "small": BlockLoadProfile(4, 64, 0.00001),
        "medium": BlockLoadProfile(12, 256, 0.00001),
        "mainnet-like": BlockLoadProfile(96, 512, 0.00001),
    }
    initial_topology_edges = (
        ("tank-0001", "tank-0002"),
        ("tank-0002", "tank-0003"),
    )
    delayed_topology_edges = (
        ("tank-0004", "tank-0002"),
        ("tank-0004", "tank-0003"),
        ("tank-0005", "tank-0003"),
    )
    configured_network_conditions = {
        "tank-0001": {"delay_ms": 8, "jitter_ms": 2, "loss_percent": 0.0},
        "tank-0002": {"delay_ms": 24, "jitter_ms": 5, "loss_percent": 0.0},
        "tank-0003": {"delay_ms": 65, "jitter_ms": 12, "loss_percent": 0.0},
        "tank-0004": {"delay_ms": 120, "jitter_ms": 25, "loss_percent": 0.0},
        "tank-0005": {"delay_ms": 180, "jitter_ms": 40, "loss_percent": 0.2},
    }

    connection_lifetime_profiles = (
        ConnectionLifetimeProfile("very-short", 3.0, 10.0, 0.25),
        ConnectionLifetimeProfile("short", 15.0, 45.0, 0.35),
        ConnectionLifetimeProfile("medium", 60.0, 180.0, 0.25),
        ConnectionLifetimeProfile("long", 240.0, 600.0, 0.15),
    )
    transient_connection_types = (
        ("outbound-full-relay", 0.60),
        ("block-relay-only", 0.20),
        ("addr-fetch", 0.10),
        ("feeler", 0.10),
    )
    transient_transport_types = (("v2", 1.0),)

    def __init__(
        self,
        namespace: str,
        commands: CommandRunner,
        seed: str,
        block_profile: str,
        connection_churn: bool = False,
        connection_events_path: Path | None = None,
        churn_min_interval: float = 4.0,
        churn_max_interval: float = 15.0,
        churn_max_active: int = 3,
        timing_profile: str = "accelerated",
        coverage_profile: bool = False,
        node_start_profile: str = "fresh",
        steady_state_coverage: bool = False,
        activity_profile: str = "legacy",
    ):
        self.activity_profile = activity_profile
        if activity_profile not in {"legacy", "varied-v1"}:
            raise ValueError("Unknown activity profile")
        self.variable_activity = None
        self.timing_profile = timing_profile
        self.coverage_profile = coverage_profile
        self.node_start_profile = node_start_profile
        self.steady_state_coverage = steady_state_coverage
        self.chain_bootstrap = None
        self.steady_coverage = None
        self.successful_transactions = []
        self.block_mean_seconds = {
            "mainnet": 600.0,
            "spaced": 150.0,
            "accelerated": 17.0,
        }[timing_profile]
        # A 60-minute capture may contain no blocks. Give each wallet enough
        # independent confirmed coins for its normal arrivals, including miner
        # load payments. This is lab funding, not a mainnet wallet model.
        self.funding_outputs_per_wallet = {
            "accelerated": 100,
            "spaced": 512,
            "mainnet": 2048,
        }[timing_profile]
        self._miner_funded = False
        self.transaction_activity: dict[str, dict[str, dict[str, object]]] = {
            "mesh": {},
            "block_load": {},
        }
        if timing_profile in {"mainnet", "spaced"}:
            self.connection_lifetime_profiles = (
                ConnectionLifetimeProfile("short", 10, 120, 0.15),
                ConnectionLifetimeProfile("medium", 120, 1800, 0.25),
                ConnectionLifetimeProfile("long", 1800, 14400, 0.60),
            )
        self.namespace = namespace
        self.commands = commands
        self.rng = random.Random(seed)
        self.seed_for_bootstrap = seed
        self.block_profile_name = block_profile
        self.block_profile = self.block_load_profiles[block_profile]
        self.nodes_by_name = {
            pod_name: BitcoinNode(pod_name, namespace, commands) for pod_name in self.node_names
        }
        self.nodes = [self.nodes_by_name[pod_name] for pod_name in self.node_names]
        self.initial_nodes = [self.nodes_by_name[pod_name] for pod_name in self.initial_node_names]
        self.delayed_nodes = [self.nodes_by_name[pod_name] for pod_name in self.delayed_node_names]
        self.active_nodes = list(self.initial_nodes)
        self.miner = self.nodes_by_name[self.miner_name]
        self.traffic_nodes = [
            node for node in self.active_nodes if node.pod_name != self.miner_name
        ]
        self.delayed_nodes_joined = False
        self.node_addresses: dict[str, dict[str, str | int]] = {}
        self.block_output_addresses: list[str] = []
        self.network_condition_status: dict[str, dict[str, object]] = {}
        self.connection_churn = connection_churn
        self.connection_events_path = connection_events_path
        self.churn_min_interval = churn_min_interval
        self.churn_max_interval = churn_max_interval
        self.churn_max_active = churn_max_active
        self.active_churn_connections: dict[str, ActiveConnection] = {}
        self.connection_event_counts: dict[str, int] = {}
        self._next_session_number = 1
        self.load_transaction_failures = 0
        self.consecutive_load_transaction_failures = 0

    @classmethod
    def profile_metadata(cls) -> dict[str, dict[str, object]]:
        return {
            node_name: profile.metadata() for node_name, profile in cls.traffic_profiles.items()
        }

    @classmethod
    def block_profile_metadata(cls, name: str) -> dict[str, object]:
        return cls.block_load_profiles[name].metadata()

    def connection_lifetime_metadata(self) -> list[dict[str, float | str]]:
        return [profile.metadata() for profile in self.connection_lifetime_profiles]

    def transaction_workload_metadata(self) -> dict[str, object]:
        return {
            "activity_profile": self.activity_profile,
            "arrival_process": (
                self.variable_activity.metadata() if self.variable_activity else None
            ),
            "input_policy": "confirmed inputs only (send options.minconf=1)",
            "funding_outputs_per_wallet": self.funding_outputs_per_wallet,
            "funding_output_amount_btc": 0.05,
            "fee_shortfall_recovery": "one retry for the explicit pre-broadcast fee-shortfall bug; "
            "fee deducted across requested outputs, recipient count unchanged",
            "fee_shortfall_recoveries_by_node": {
                name: node.fee_shortfall_recoveries for name, node in self.nodes_by_name.items()
            },
            "maximum_failed_fraction_per_sender": 0.1,
            "activity": {
                kind: {name: dict(stats) for name, stats in senders.items()}
                for kind, senders in self.transaction_activity.items()
            },
        }

    def transaction_quality_errors(self) -> list[str]:
        return [
            f"Bitcoin {kind} sender {name}: >10% failed transaction attempts "
            f"({stats['failed']}/{stats['attempted']}); last RPC error: {stats['last_error']}"
            for kind, senders in self.transaction_activity.items()
            for name, stats in senders.items()
            if stats["failed"] / max(1, stats["attempted"]) > 0.1
        ]

    def prepare(self) -> None:
        self._wait_for_nodes()
        self._cache_node_addresses()
        for node in self.nodes:
            node.create_wallet()
        if self.node_start_profile == "mixed":
            try:
                self.chain_bootstrap = PreloadedChain(
                    self.nodes,
                    self.miner,
                    self.initial_nodes,
                    self.funding_outputs_per_wallet,
                    self.block_profile,
                    self.seed_for_bootstrap,
                    (self.connection_events_path.parent if self.connection_events_path else None),
                    late_blocks=self.steady_state_coverage,
                )
                self.chain_bootstrap.prepare()
                self._miner_funded = True
                self._connect_edges(self.initial_topology_edges)
                self._collect_network_condition_status()
                self._wait_until_nodes_have_balance(self.traffic_nodes)
                self._prepare_block_output_addresses()
                if not self.coverage_profile:
                    self._join_delayed_nodes()
                if self.steady_state_coverage:
                    self.steady_coverage = SteadyStateCoverage(
                        self.nodes_by_name["tank-0002"],
                        [self.miner, self.nodes_by_name["tank-0003"]],
                        self.chain_bootstrap.history,
                        self.seed_for_bootstrap,
                        (
                            self.connection_events_path.parent
                            if self.connection_events_path
                            else None
                        ),
                    )
                    self.steady_coverage.prepare()
                    self.steady_coverage.preflight()
                self.chain_bootstrap.metadata["active_nodes_before_capture"] = {}
                expected_tip = self.miner.cli("getbestblockhash")
                for node in self.active_nodes:
                    state = json.loads(node.cli("getblockchaininfo"))
                    if state["initialblockdownload"] or state["bestblockhash"] != expected_tip:
                        raise ChainPreparationError(
                            f"{node.pod_name}: not ready to serve the common chain"
                        )
                    self.chain_bootstrap.metadata["active_nodes_before_capture"][node.pod_name] = {
                        k: state[k]
                        for k in (
                            "blocks",
                            "headers",
                            "bestblockhash",
                            "initialblockdownload",
                        )
                    }
                return
            except ChainPreparationError as error:
                raise UserFacingError(str(error)) from error
        self._connect_edges(self.initial_topology_edges)
        self._collect_network_condition_status()
        self.miner.generate_blocks(120)
        self._wait_for_height(120, self.active_nodes)
        self._fund_nodes(self.traffic_nodes)
        self._wait_until_nodes_have_balance(self.traffic_nodes)
        self._prepare_block_output_addresses()
        # The coverage profile measures a late node's full-block catch-up over v2.
        # Normal captures keep initial sync and funding outside the measurement.
        if not self.coverage_profile:
            self._join_delayed_nodes()

    def run_until(self, deadline: float) -> None:
        if self.activity_profile == "varied-v1":
            self.variable_activity = VariableActivity(
                self.seed_for_bootstrap,
                self.node_names,
                {name: p.tx_probability for name, p in self.traffic_profiles.items()},
                self.block_mean_seconds / self.block_profile.transactions_per_block,
            )
        if self.steady_coverage:
            self.steady_coverage.activity_profile = self.activity_profile
            self.steady_coverage.begin(time.time(), deadline)
        next_block_time = time.time() + self._next_block_interval()
        next_transaction_time = time.time() + self._next_transaction_interval()
        next_load_time = time.time() + self._next_load_interval()
        delayed_join_fraction = 0.1 if self.coverage_profile else 0.5
        delayed_join_time = time.time() + max(0, deadline - time.time()) * delayed_join_fraction
        next_connection_time = time.time() + self._next_churn_interval()
        while time.time() < deadline:
            now = time.time()
            if self.steady_coverage:
                try:
                    self.steady_coverage.tick(now)
                except ChainPreparationError as error:
                    raise UserFacingError(str(error)) from error
            self._disconnect_expired_connections(now)
            if not self.delayed_nodes_joined and now >= delayed_join_time:
                self._join_delayed_nodes_safely()
            if self.connection_churn and now >= next_connection_time:
                self._prune_connections_closed_by_core(now)
                self._start_churn_connection_safely(now)
                next_connection_time = now + self._next_churn_interval()
            if self.variable_activity:
                senders = list(self.active_nodes)
                self.rng.shuffle(senders)
                for sender in senders:
                    if self.variable_activity.ready(sender.pod_name, time.time()):
                        peers = [n for n in self.active_nodes if n.pod_name != sender.pod_name]
                        receiver = self.rng.choice(peers)
                        if sender.balance() > 0.001:
                            self._submit_transaction(
                                sender,
                                self._transaction_outputs(sender, receiver),
                                "mesh",
                            )
                if self.variable_activity.ready("block_load", time.time()):
                    self._generate_load_transaction()
            if not self.variable_activity and now >= next_transaction_time:
                self._send_mesh_transactions_safely()
                next_transaction_time = now + self._next_transaction_interval()
            if not self.variable_activity and now >= next_load_time:
                self._generate_load_transaction()
                next_load_time = time.time() + self._next_load_interval()
            if now >= next_block_time:
                self._generate_block_safely()
                next_block_time = time.time() + self._next_block_interval()
            time.sleep(1)
        self._record_open_connections_at_capture_end(time.time())

    def connection_churn_metadata(self) -> dict[str, object]:
        return {
            "enabled": self.connection_churn,
            "new_connection_interval_seconds": (
                f"uniform[{self.churn_min_interval}, {self.churn_max_interval}]"
            ),
            "maximum_simultaneous_transient_connections": self.churn_max_active,
            "lifetime_profiles": self.connection_lifetime_metadata(),
            "connection_types": [
                {"name": name, "weight": weight} for name, weight in self.transient_connection_types
            ],
            "transport_types": [
                {"name": name, "weight": weight} for name, weight in self.transient_transport_types
            ],
            "event_counts": dict(sorted(self.connection_event_counts.items())),
            "event_artifact": ("connection-events.jsonl" if self.connection_churn else None),
            "note": "Connection events are validation labels and are not passive detector inputs.",
        }

    def _next_churn_interval(self) -> float:
        return self.rng.uniform(self.churn_min_interval, self.churn_max_interval)

    def _start_churn_connection_safely(self, now: float) -> None:
        try:
            self._start_churn_connection(now)
        except (RuntimeError, subprocess.CalledProcessError) as exception:
            print(f"[run] transient connection skipped: {exception}")

    def _start_churn_connection(self, now: float) -> None:
        if len(self.active_churn_connections) >= self.churn_max_active:
            return
        candidates = self._available_churn_pairs()
        if not candidates:
            return

        source, target = self.rng.choice(candidates)
        profile = self.rng.choices(
            self.connection_lifetime_profiles,
            weights=[item.weight for item in self.connection_lifetime_profiles],
            k=1,
        )[0]
        connection_type = self._weighted_name(self.transient_connection_types)
        requested_transport = self._weighted_name(self.transient_transport_types)
        planned_duration = self.rng.uniform(profile.minimum_seconds, profile.maximum_seconds)
        session_id = f"bitcoin-session-{self._next_session_number:06d}"
        self._next_session_number += 1
        common = {
            "session_id": session_id,
            "source": source.pod_name,
            "source_ip": source.pod_ip(),
            "source_p2p_address": source.p2p_address(),
            "target": target.pod_name,
            "target_ip": target.pod_ip(),
            "target_p2p_address": target.p2p_address(),
            "lifetime_profile": profile.name,
            "connection_type": connection_type,
            "requested_transport": requested_transport,
            "planned_duration_seconds": planned_duration,
        }
        self._record_connection_event("connect_requested", now, **common)
        source.add_transient_connection(
            target,
            connection_type,
            use_v2_transport=requested_transport == "v2",
        )

        peer_info = self._wait_for_outbound_connection(source, target)
        connected_at = time.time()
        if peer_info is None:
            source.disconnect_peer(target)
            self._record_connection_event("connect_failed", connected_at, **common)
            return

        connection = ActiveConnection(
            session_id=session_id,
            source=source,
            target=target,
            lifetime_profile=profile.name,
            connection_type=connection_type,
            requested_transport=requested_transport,
            connected_at=connected_at,
            disconnect_at=connected_at + planned_duration,
            peer_id=self._optional_int(peer_info.get("id")),
            transport_protocol=self._optional_string(peer_info.get("transport_protocol_type")),
            local_address=self._optional_string(peer_info.get("addrbind")),
        )
        self.active_churn_connections[session_id] = connection
        self._record_connection_event(
            "connected",
            connected_at,
            **common,
            peer_id=connection.peer_id,
            transport_protocol=connection.transport_protocol,
            local_address=connection.local_address,
            planned_disconnect_timestamp=connection.disconnect_at,
        )

    def _available_churn_pairs(self) -> list[tuple[BitcoinNode, BitcoinNode]]:
        permanent_pairs = {
            frozenset(edge) for edge in self.initial_topology_edges + self.delayed_topology_edges
        }
        active_pairs = {
            frozenset((connection.source.pod_name, connection.target.pod_name))
            for connection in self.active_churn_connections.values()
        }
        outbound_by_source = {
            source.pod_name: source.outbound_peer_addresses() for source in self.active_nodes
        }
        pairs = []
        for source in self.active_nodes:
            for target in self.active_nodes:
                pair = frozenset((source.pod_name, target.pod_name))
                if source is target or target.pod_name == "tank-0005":
                    continue
                if pair in permanent_pairs or pair in active_pairs:
                    continue
                if target.p2p_address() in outbound_by_source[source.pod_name]:
                    continue
                pairs.append((source, target))
        return pairs

    @staticmethod
    def _wait_for_outbound_connection(
        source: BitcoinNode,
        target: BitcoinNode,
    ) -> dict[str, object] | None:
        latest_peer_info = None
        for _ in range(20):
            peer_info = source.outbound_connection_to(target)
            if peer_info is not None:
                latest_peer_info = peer_info
                if peer_info.get("transport_protocol_type") in {"v1", "v2"}:
                    return peer_info
            time.sleep(0.25)
        return None

    def _disconnect_expired_connections(self, now: float) -> None:
        expired = [
            connection
            for connection in self.active_churn_connections.values()
            if now >= connection.disconnect_at
        ]
        for connection in expired:
            connection.source.disconnect_peer(connection.target)
            event_data = self._connection_event_data(connection)
            self._record_connection_event("disconnect_requested", now, **event_data)
            disconnected_at = time.time()
            for _ in range(12):
                if not connection.source.has_outbound_connection_to(connection.target):
                    break
                time.sleep(0.25)
                disconnected_at = time.time()
            is_disconnected = not connection.source.has_outbound_connection_to(connection.target)
            action = "disconnected" if is_disconnected else "disconnect_unconfirmed"
            self._record_connection_event(action, disconnected_at, **event_data)
            self.active_churn_connections.pop(connection.session_id, None)

    def _prune_connections_closed_by_core(self, timestamp: float) -> None:
        closed = [
            connection
            for connection in self.active_churn_connections.values()
            if not connection.source.has_outbound_connection_to(connection.target)
        ]
        for connection in closed:
            self._record_connection_event(
                "disconnected_by_core",
                timestamp,
                **self._connection_event_data(connection),
            )
            self.active_churn_connections.pop(connection.session_id, None)

    def _record_open_connections_at_capture_end(self, timestamp: float) -> None:
        for connection in self.active_churn_connections.values():
            self._record_connection_event(
                "capture_ended_while_connected",
                timestamp,
                **self._connection_event_data(connection),
            )

    def _connection_event_data(self, connection: ActiveConnection) -> dict[str, object]:
        return {
            "session_id": connection.session_id,
            "source": connection.source.pod_name,
            "source_ip": connection.source.pod_ip(),
            "source_p2p_address": connection.source.p2p_address(),
            "target": connection.target.pod_name,
            "target_ip": connection.target.pod_ip(),
            "target_p2p_address": connection.target.p2p_address(),
            "lifetime_profile": connection.lifetime_profile,
            "connection_type": connection.connection_type,
            "requested_transport": connection.requested_transport,
            "connected_timestamp": connection.connected_at,
            "planned_disconnect_timestamp": connection.disconnect_at,
            "peer_id": connection.peer_id,
            "transport_protocol": connection.transport_protocol,
            "local_address": connection.local_address,
        }

    def _record_connection_event(self, action: str, timestamp: float, **details: object) -> None:
        self.connection_event_counts[action] = self.connection_event_counts.get(action, 0) + 1
        if self.connection_events_path is None:
            return
        event = {
            "timestamp": timestamp,
            "timestamp_utc": datetime.fromtimestamp(timestamp, UTC).isoformat(),
            "action": action,
            **details,
        }
        with self.connection_events_path.open("a", encoding="utf-8") as event_file:
            event_file.write(json.dumps(event, sort_keys=True) + "\n")

    @staticmethod
    def _optional_int(value: object) -> int | None:
        try:
            return int(value) if value is not None else None
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _optional_string(value: object) -> str | None:
        return str(value) if value is not None else None

    def _weighted_name(self, choices: tuple[tuple[str, float], ...]) -> str:
        names, weights = zip(*choices)
        return self.rng.choices(names, weights=weights, k=1)[0]

    def _wait_for_nodes(self) -> None:
        for node in self.nodes:
            node.wait_until_rpc_ready()

    def _cache_node_addresses(self) -> None:
        self.node_addresses = {node.pod_name: node.connection_info() for node in self.nodes}

    def _connect_edges(
        self,
        edges: tuple[tuple[str, str], ...],
    ) -> None:
        for _ in range(60):
            pending_edges = [
                (source_name, target_name)
                for source_name, target_name in edges
                if not self.nodes_by_name[source_name].has_outbound_connection_to(
                    self.nodes_by_name[target_name]
                )
            ]
            if not pending_edges:
                return
            for source_name, target_name in pending_edges:
                self.nodes_by_name[source_name].add_peer(self.nodes_by_name[target_name])
            time.sleep(2)
        diagnostics = {
            source_name: sorted(self.nodes_by_name[source_name].outbound_peer_addresses())
            for source_name in sorted({source for source, _ in pending_edges})
        }
        raise UserFacingError(
            "Bitcoin topology edges did not connect. "
            f"Pending edges: {pending_edges}. Connected outbound peers: {diagnostics}"
        )

    def _join_delayed_nodes_safely(self) -> None:
        try:
            self._join_delayed_nodes()
        except (RuntimeError, subprocess.CalledProcessError) as exception:
            print(f"[run] delayed node join skipped: {exception}")

    def _join_delayed_nodes(self) -> None:
        print("[run] joining delayed Bitcoin nodes")
        current_height = self.miner.block_count()
        self._connect_edges(self.delayed_topology_edges)

        self._wait_for_height(current_height, self.delayed_nodes)
        if self.node_start_profile != "mixed":
            self._fund_nodes(self.delayed_nodes)
        self._wait_until_nodes_have_balance(self.delayed_nodes)
        self.active_nodes.extend(self.delayed_nodes)
        self.traffic_nodes = [
            node for node in self.active_nodes if node.pod_name != self.miner_name
        ]
        self.delayed_nodes_joined = True

    def _collect_network_condition_status(self) -> None:
        for node in self.nodes:
            output = self.commands.output(
                "kubectl",
                "-n",
                self.namespace,
                "logs",
                node.pod_name,
                "--container",
                "latency-shaper",
            ).strip()
            configured = dict(self.configured_network_conditions[node.pod_name])
            self.network_condition_status[node.pod_name] = {
                **configured,
                "applied": "[netem] applied" in output,
                "sidecar_output": output,
            }

    def _fund_nodes(self, nodes: list[BitcoinNode]) -> None:
        recipients = list(nodes)
        if not self._miner_funded:
            recipients.append(self.miner)
        for node in recipients:
            addresses = node.new_addresses(self.funding_outputs_per_wallet)
            self.miner.send_many({address: 0.05 for address in addresses})
        self.miner.generate_blocks(1)
        self._wait_for_height(self.miner.block_count(), self.active_nodes + nodes)
        self._miner_funded = True

    def _wait_for_height(
        self, expected_height: int, nodes: list[BitcoinNode] | None = None
    ) -> None:
        watched_nodes = nodes or self.active_nodes
        for _ in range(90):
            heights = [node.block_count() for node in watched_nodes]
            if min(heights) >= expected_height:
                return
            time.sleep(2)
        raise RuntimeError(f"Bitcoin nodes did not reach height {expected_height}")

    def _wait_until_nodes_have_balance(self, nodes: list[BitcoinNode]) -> None:
        for _ in range(60):
            balances = [node.balance() for node in nodes]
            if all(balance > 0 for balance in balances):
                return
            time.sleep(2)
        raise RuntimeError("Bitcoin nodes did not receive spendable balance")

    def _send_mesh_transactions_safely(self) -> None:
        # Wallet rejections are handled per sender, so one failed payment does
        # not suppress the other senders for this round. Other errors are fatal.
        self._send_mesh_transactions()

    def _send_mesh_transactions(self) -> None:
        for index, sender in enumerate(self.active_nodes):
            if sender.balance() <= 0.001:
                continue
            profile = self.traffic_profiles[sender.pod_name]
            if self.rng.random() > profile.tx_probability:
                continue
            receiver = self.active_nodes[(index + 1) % len(self.active_nodes)]
            self._submit_transaction(sender, self._transaction_outputs(sender, receiver), "mesh")

    def _transaction_outputs(self, sender: BitcoinNode, receiver: BitcoinNode) -> dict[str, float]:
        profile = self.traffic_profiles[sender.pod_name]
        output_count = self.rng.choice(profile.output_choices)
        return {
            receiver.new_address(): self._transaction_amount(profile) for _ in range(output_count)
        }

    def _transaction_amount(self, profile: NodeTrafficProfile) -> float:
        return self.rng.uniform(profile.amount_min, profile.amount_max)

    def _next_transaction_interval(self) -> float:
        return self.rng.uniform(2.0, 9.0)

    def _next_block_interval(self) -> float:
        if self.timing_profile == "spaced":
            return self.rng.uniform(120.0, 180.0)
        return self.rng.expovariate(1.0 / self.block_mean_seconds)

    def _next_load_interval(self) -> float:
        return self.rng.expovariate(
            self.block_profile.transactions_per_block / self.block_mean_seconds
        )

    def _generate_load_transaction(self) -> None:
        # Distributed arrivals avoid a deterministic burst just before mining.
        count = self.rng.randint(
            max(1, len(self.block_output_addresses) // 4),
            len(self.block_output_addresses),
        )
        addresses = self.rng.sample(self.block_output_addresses, count)
        self._submit_transaction(
            self.miner,
            {address: self.block_profile.output_amount for address in addresses},
            "block_load",
        )
        stats = self.transaction_activity["block_load"][self.miner.pod_name]
        self.load_transaction_failures = stats["failed"]
        self.consecutive_load_transaction_failures = stats["consecutive_failures"]

    def _submit_transaction(
        self, sender: BitcoinNode, outputs: dict[str, float], kind: str
    ) -> bool:
        stats = self.transaction_activity[kind].setdefault(
            sender.pod_name,
            {
                "attempted": 0,
                "succeeded": 0,
                "failed": 0,
                "consecutive_failures": 0,
                "last_error": None,
            },
        )
        stats["attempted"] += 1
        try:
            txid = sender.send_many(outputs)
        except subprocess.CalledProcessError as exception:
            detail = (exception.stderr or exception.stdout or "").strip()
            stats["failed"] += 1
            stats["consecutive_failures"] += 1
            stats["last_error"] = detail or str(exception)
            if exception.returncode != 6:
                raise UserFacingError(
                    f"{kind} transaction failed on {sender.pod_name}: {detail or exception}"
                ) from exception
            print(
                f"[run] {kind} transaction skipped on {sender.pod_name} ({len(outputs)} outputs, "
                f"{stats['consecutive_failures']} consecutive): "
                f"{detail or 'Bitcoin Core wallet RPC -6'}",
                flush=True,
            )
            if stats["consecutive_failures"] >= 24:
                raise UserFacingError(
                    f"24 consecutive {kind} transactions failed on {sender.pod_name}; "
                    "aborting capture because its workload is invalid. Last RPC error: "
                    f"{detail or 'Bitcoin Core wallet RPC -6'}"
                ) from exception
            return False
        else:
            stats["succeeded"] += 1
            stats["consecutive_failures"] = 0
            event = {
                "timestamp": time.time(),
                "sender": sender.pod_name,
                "kind": kind,
                "txid": txid,
                "outputs": len(outputs),
            }
            self.successful_transactions.append(event)
            if self.connection_events_path is not None:
                with self.connection_events_path.with_name("transaction-events.jsonl").open(
                    "a"
                ) as stream:
                    stream.write(json.dumps(event) + "\n")
            return True

    def startup_metadata(self):
        return {
            "profile": self.node_start_profile,
            "chain": self.chain_bootstrap.metadata if self.chain_bootstrap else None,
            "steady_state_coverage": (
                self.steady_coverage.metadata() if self.steady_coverage else {"enabled": False}
            ),
        }

    def activity_coverage_errors(self, started, ended):
        if not self.steady_coverage or started is None or ended is None:
            return []
        errors = self.steady_coverage.quality_errors(started, ended)
        for third in range(3):
            if not any(
                e["kind"] == "mesh"
                and started + (ended - started) * third / 3
                <= e["timestamp"]
                < started + (ended - started) * (third + 1) / 3
                for e in self.successful_transactions
            ):
                errors.append(f"No successful mesh transaction in measurement third {third + 1}")
        return errors

    def _generate_block_safely(self) -> None:
        try:
            before = time.time()
            self.miner.generate_blocks(1)
            block_hash = self.miner.cli("getbestblockhash")
            block = json.loads(self.miner.cli("getblock", block_hash, "1"))
            if self.connection_events_path is not None:
                with self.connection_events_path.with_name("block-events.jsonl").open(
                    "a"
                ) as stream:
                    stream.write(
                        json.dumps(
                            {
                                "timestamp": before,
                                "hash": block_hash,
                                "height": block.get("height"),
                                "size": block.get("size"),
                                "weight": block.get("weight"),
                                "transactions": block.get("nTx"),
                            }
                        )
                        + "\n"
                    )
        except subprocess.CalledProcessError as exception:
            raise UserFacingError(f"Block generation failed: {exception}") from exception

    def _prepare_block_output_addresses(self) -> None:
        receivers = self.traffic_nodes or [self.miner]
        self.block_output_addresses = []
        for index, receiver in enumerate(receivers):
            count = len(range(index, self.block_profile.outputs_per_transaction, len(receivers)))
            if count:
                self.block_output_addresses.extend(receiver.new_addresses(count))
