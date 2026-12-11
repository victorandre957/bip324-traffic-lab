"""Run lifecycle: preflight, isolated deployment, capture, quality and cleanup."""

from __future__ import annotations
import json
import shutil
import subprocess
import time
from pathlib import Path
import argparse
import fcntl
import socket
import uuid
import hashlib
import secrets
import sys
from datetime import UTC, datetime
from . import network as NETEM
from .config import (
    SimulationPaths,
    NodeTrafficProfile,
    BlockLoadProfile,
    ConnectionLifetimeProfile,
    ActiveConnection,
)
from .errors import UserFacingError
from .process import CommandRunner
from .provenance import source_files
from .node import BitcoinNode
from .workload import BitcoinTrafficGenerator
from .capture import SnifferDeployment
from .capture_quality import CLIENT_ROLES, noise_metrics, evaluate_capture
from .preloaded_chain import observed_activity_coverage


def source_signature(root: Path) -> str:
    digest = hashlib.sha256()
    for path in source_files(root):
        digest.update(str(path.relative_to(root)).encode())
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


class SimulationRunner:
    noise_profiles = {
        "baseline": {"http_clients": 1, "https_clients": 1, "obfs4_shaped_clients": 1},
        "background-heavy": {
            "http_clients": 4,
            "https_clients": 16,
            "obfs4_shaped_clients": 2,
        },
    }
    noise_components = (
        "bitcoin-traffic",
        "http-server",
        "http-client",
        "https-server",
        "https-client",
        "streaming-server",
        "streaming-client",
        "obfs4-server",
        "obfs4-client",
        "tor-da",
        "tor-relay",
        "tor-client",
        "torrent-seeder",
        "torrent-leecher",
    )

    def __init__(
        self,
        duration_minutes: int,
        namespace: str,
        paths: SimulationPaths,
        seed: str | None = None,
        block_profile: str = "medium",
        connection_churn: bool = False,
        churn_min_interval: float = 4.0,
        churn_max_interval: float = 15.0,
        churn_max_active: int = 3,
        noise_profile: str = "background-heavy",
        timing_profile: str = "accelerated",
        warmup_timeout: int = 600,
        decoy_packets: int = 0,
        bitcoin_image: str = "bip324-traffic-lab-bitcoin:31.99.0-baseline",
        p2p_port_mode: str = "fixed",
        dataset_purpose: str = "training",
        coverage_profile: bool = False,
        node_start_profile: str = "fresh",
        steady_state_coverage: bool = False,
        random_seed: str | None = None,
        network_profile: str = "legacy",
        activity_profile: str = "legacy",
    ):
        self.duration_minutes = duration_minutes
        self.namespace = namespace or f"bip324-{uuid.uuid4().hex[:12]}"
        self.paths = paths
        self.seed = seed or self._generate_seed()
        self.random_seed = random_seed or self.seed
        if network_profile not in NETEM.PROFILES:
            raise UserFacingError("Unknown network profile")
        self.network_profile = network_profile
        if activity_profile not in {"legacy", "varied-v1"}:
            raise UserFacingError("Unknown activity profile")
        self.activity_profile = activity_profile
        self.shared_network_conditions = {}
        self.block_profile = block_profile
        self.connection_churn = connection_churn
        self.churn_min_interval = churn_min_interval
        self.churn_max_interval = churn_max_interval
        self.churn_max_active = churn_max_active
        self.noise_profile = noise_profile
        self.timing_profile = timing_profile
        self.warmup_timeout = warmup_timeout
        self.decoy_packets = decoy_packets
        self.bitcoin_image = bitcoin_image
        self.p2p_port_mode = p2p_port_mode
        self.dataset_purpose = dataset_purpose
        self.coverage_profile = coverage_profile
        self.node_start_profile = node_start_profile
        self.steady_state_coverage = steady_state_coverage
        if node_start_profile not in {"fresh", "mixed"}:
            raise UserFacingError("Unknown node start profile")
        if steady_state_coverage and (node_start_profile != "mixed" or duration_minutes < 10):
            raise UserFacingError(
                "Steady-state coverage requires mixed node starts and at least 10 minutes"
            )
        if p2p_port_mode == "randomized" and dataset_purpose != "validation-only":
            raise UserFacingError("Randomized-port cases must be validation-only, never training")
        if ":" not in bitcoin_image or "@" in bitcoin_image:
            raise UserFacingError("Provide a tagged Bitcoin image (repository:tag)")
        self.capture_started_at = None
        self.capture_ended_at = None
        self.runtime_provenance = {}
        self.capture_quality = {"accepted": False, "errors": ["not validated"]}
        self._owns_namespace = False
        self._owns_cluster_lock = False
        self.configuration_signature = source_signature(self.paths.simulation_root)
        self.run_started_at = datetime.now(UTC).isoformat()
        self.commands = CommandRunner()
        self._run_directory: Path | None = None
        self.bitcoin_node_addresses: dict[str, dict[str, str | int]] = {}
        self.bitcoin_network_conditions: dict[str, dict[str, object]] = {}
        self.bitcoin_transaction_workload: dict[str, object] = {}
        self.bitcoin_startup: dict[str, object] = {}
        self.bitcoin_connection_churn: dict[str, object] = {
            "enabled": connection_churn,
            "event_counts": {},
        }

    @property
    def run_directory(self) -> Path:
        if self._run_directory is None:
            raise RuntimeError("run directory has not been initialized")
        return self._run_directory

    def run(self) -> None:
        sniffer = SnifferDeployment(self.namespace, self.paths, self.commands)
        traffic = None
        sniffer_pod = ""
        failure = None
        status = "failed"
        self.paths.results_root.mkdir(parents=True, exist_ok=True)
        # Host-network capture sees the whole bridge. Serialize even separate namespaces.
        with (self.paths.results_root / ".capture.lock").open("w") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise UserFacingError(
                    "Another lab capture is running in this results directory"
                ) from error
            try:
                self._check_prerequisites()
                self._check_local_images()
                self._run_directory = self._create_run_directory()
                self._write_metadata("created")
                self._isolate_run()
                self._write_metadata("warming_up")
                self._deploy_network()
                sniffer.chart_path = self.run_directory / "deployment/plugins/isp-sniffer/charts/isp-sniffer"
                self._wait_for_scenario_ready()
                traffic = BitcoinTrafficGenerator(
                    self.namespace,
                    self.commands,
                    self._derive_seed("bitcoin-traffic"),
                    self.block_profile,
                    connection_churn=self.connection_churn,
                    connection_events_path=self.run_directory / "connection-events.jsonl",
                    churn_min_interval=self.churn_min_interval,
                    churn_max_interval=self.churn_max_interval,
                    churn_max_active=self.churn_max_active,
                    timing_profile=self.timing_profile,
                    coverage_profile=self.coverage_profile,
                    node_start_profile=self.node_start_profile,
                    steady_state_coverage=self.steady_state_coverage,
                    activity_profile=self.activity_profile,
                )
                if self.network_profile == "shared-delay-v1":
                    traffic.configured_network_conditions = {
                        name: NETEM.conditions(self.random_seed, name)
                        for name in traffic.node_names
                    }
                traffic.prepare()
                self.bitcoin_node_addresses = traffic.node_addresses
                self._validate_p2p_ports()
                self.bitcoin_network_conditions = traffic.network_condition_status
                self.bitcoin_transaction_workload = traffic.transaction_workload_metadata()
                if self.node_start_profile == "mixed":
                    self.bitcoin_startup = traffic.startup_metadata()
                if not all(v["applied"] for v in self.bitcoin_network_conditions.values()):
                    raise UserFacingError("A configured network condition failed to apply")
                self._start_obfs4_noise()
                self._wait_for_noise_traffic()
                if self.network_profile == "shared-delay-v1":
                    self._validate_shared_network_conditions()
                self._record_provenance(traffic)
                sniffer.node_name = self.runtime_provenance["node_name"]
                sniffer.pod_ips = sorted({p["status"]["podIP"] for p in self._pods()["items"]})
                sniffer_pod = sniffer.deploy()
                self.capture_started_at = time.time()
                self._write_metadata("running")
                self._run_capture_window(traffic)
            except BaseException as error:
                failure = error
            finally:
                errors = []
                if traffic is not None:
                    self.bitcoin_transaction_workload = traffic.transaction_workload_metadata()
                    errors.extend(traffic.transaction_quality_errors())
                if sniffer_pod:
                    try:
                        self._stop_packet_capture(sniffer_pod)
                    except Exception as error:
                        errors.append(f"stopping capture: {error}")
                    self.capture_ended_at = time.time()
                    if traffic is not None and self.steady_state_coverage:
                        errors.extend(
                            traffic.activity_coverage_errors(
                                self.capture_started_at, self.capture_ended_at
                            )
                        )
                        self.bitcoin_startup = traffic.startup_metadata()
                    try:
                        self._collect_results(sniffer_pod)
                        if self.steady_state_coverage:
                            coverage = observed_activity_coverage(
                                self.run_directory,
                                self.capture_started_at,
                                self.capture_ended_at,
                            )
                            (self.run_directory / "activity-coverage.json").write_text(
                                json.dumps(coverage, indent=2)
                            )
                            errors.extend(coverage["errors"])
                        pods = json.loads((self.run_directory / "pods.json").read_text())
                        self.capture_quality = evaluate_capture(
                            self.run_directory,
                            pods,
                            self.capture_started_at,
                            self.capture_ended_at,
                            self.duration_minutes * 60,
                            self.connection_churn,
                        )
                        errors.extend(self.capture_quality["errors"])
                    except Exception as error:
                        errors.append(f"collecting/validating artifacts: {error}")
                elif self._owns_namespace and self._run_directory:
                    try:
                        self._write_network_diagnostics()
                        self._collect_noise_logs()
                    except Exception as error:
                        errors.append(f"startup diagnostics: {error}")
                # Only delete a namespace created by this invocation. Never broad uninstall.
                if self._owns_namespace:
                    try:
                        self._stop_network()
                    except Exception as error:
                        errors.append(f"namespace cleanup: {error}")
                if self._owns_cluster_lock:
                    try:
                        self.commands.run(
                            "kubectl",
                            "-n",
                            "default",
                            "delete",
                            "configmap",
                            "bip324-traffic-lab-lock",
                            "--wait=true",
                        )
                    except Exception as error:
                        errors.append(f"cluster lock cleanup: {error}")
                if source_signature(self.paths.simulation_root) != self.configuration_signature:
                    errors.append("Lab source changed during the run; use a frozen configuration")
                if failure:
                    errors.append(str(failure) or type(failure).__name__)
                if errors:
                    self.capture_quality["accepted"] = False
                    self.capture_quality["errors"] = list(dict.fromkeys(errors))
                status = (
                    "finished" if self.capture_quality["accepted"] and not failure else "failed"
                )
                if self._run_directory:
                    (self.run_directory / "capture-quality.json").write_text(
                        json.dumps(self.capture_quality, indent=2) + "\n"
                    )
                    self._write_metadata(status)
            if failure:
                raise failure
            if status != "finished":
                raise UserFacingError(f"Capture rejected: {self.capture_quality['errors']}")
            print(f"[run] accepted results: {self.run_directory}; seed: {self.seed}")

    def _isolate_run(self) -> None:
        try:
            self.commands.run(
                "kubectl",
                "-n",
                "default",
                "create",
                "configmap",
                "bip324-traffic-lab-lock",
                f"--from-literal=namespace={self.namespace}",
                f"--from-literal=host={socket.gethostname()}",
            )
        except subprocess.CalledProcessError as error:
            lock = self.commands.output(
                "kubectl",
                "-n",
                "default",
                "get",
                "configmap",
                "bip324-traffic-lab-lock",
                "--ignore-not-found",
                "-o",
                "json",
            )
            if lock:
                owner = json.loads(lock).get("data", {})
                raise UserFacingError(
                    "Lab cluster lock already exists "
                    f"(host={owner.get('host', 'unknown')}, namespace={owner.get('namespace', 'unknown')}). "
                    "Check whether that capture is active before removing the lock. "
                    "Inspect with: kubectl -n default get configmap bip324-traffic-lab-lock -o yaml; "
                    "kubectl get namespaces; kubectl get pods --all-namespaces"
                ) from error
            raise
        self._owns_cluster_lock = True
        pods = json.loads(
            self.commands.output("kubectl", "get", "pods", "--all-namespaces", "-o", "json")
        )
        stale = [
            p["metadata"]["namespace"] + "/" + p["metadata"]["name"]
            for p in pods["items"]
            if p["metadata"]["name"].startswith(("tank-", "noise-generator", "isp-sniffer"))
        ]
        if stale:
            raise UserFacingError(
                f"Existing lab pods would contaminate the bridge capture: {stale}"
            )
        self.commands.run("kubectl", "create", "namespace", self.namespace)
        self._owns_namespace = True

    def _validate_p2p_ports(self) -> None:
        for name, address in self.bitcoin_node_addresses.items():
            if name == "tank-0005":  # outbound-only, no listening port to randomize
                continue
            port = int(address["p2p_port"])
            if self.p2p_port_mode == "randomized":
                if not 49152 <= port <= 65534 or "settings.json" not in address["p2p_port_source"]:
                    raise UserFacingError(
                        f"{name} did not activate the branch's randomized port: {address}"
                    )
            elif port != 18444:
                raise UserFacingError(f"Fixed-port control unexpectedly uses port {port}")

    def _pods(self) -> dict:
        return json.loads(self._kubectl_output("get", "pods", "-o", "json"))

    def _wait_for_noise_traffic(self) -> None:
        deadline = time.monotonic() + self.warmup_timeout
        pending = []
        while time.monotonic() < deadline:
            pods = self._pods()
            clients = [
                p
                for p in pods["items"]
                if p["metadata"].get("labels", {}).get("role") in CLIENT_ROLES
            ]
            if {p["metadata"]["labels"]["role"] for p in clients} != set(CLIENT_ROLES):
                raise UserFacingError("Noise deployment is missing a required client family")
            pending = []
            for pod in clients:
                name = pod["metadata"]["name"]
                records = noise_metrics(
                    self.commands.output(
                        "kubectl",
                        "-n",
                        self.namespace,
                        "logs",
                        name,
                        "--all-containers=true",
                        "--tail=100",
                    )
                )
                if not any(
                    r.get("ok") is True
                    and r.get("received_bytes", 0) + r.get("sent_bytes", 0) > 0
                    and time.time() - r["timestamp"] < 180
                    for r in records
                ):
                    pending.append(name)
            if not pending:
                return
            print(
                f"[run] warming up; waiting for useful traffic from {pending}",
                flush=True,
            )
            time.sleep(5)
        raise UserFacingError(f"Noise warmup timed out; no useful traffic from {pending}")

    def _record_provenance(self, traffic) -> None:
        pods = self._pods()
        nodes = {p["spec"].get("nodeName") for p in pods["items"]}
        if len(nodes) != 1 or None in nodes:
            raise UserFacingError(
                "Bridge observation requires all lab pods on a single Kubernetes node"
            )
        self.runtime_provenance = {
            "lab_commit": self.commands.output(
                "git", "-C", self.paths.simulation_root, "rev-parse", "HEAD"
            ),
            "lab_dirty": bool(
                self.commands.output(
                    "git", "-C", self.paths.simulation_root, "status", "--porcelain"
                )
            ),
            "node_name": next(iter(nodes)),
            "bitcoin": {
                node.pod_name: {
                    "networkinfo": json.loads(node.cli("getnetworkinfo")),
                    "build_manifest": node.exec(
                        "cat", "/usr/local/share/bip324-build.json", check=False
                    ),
                    "binary_sha256": node.exec("sha256sum", "/usr/local/bin/bitcoind").split()[0],
                }
                for node in traffic.nodes
            },
            "images": {
                p["metadata"]["name"]: [
                    {
                        "name": c["name"],
                        "image": c.get("image"),
                        "image_id": c.get("imageID"),
                    }
                    for c in p.get("status", {}).get("containerStatuses", [])
                ]
                for p in pods["items"]
            },
            "init_images": {
                p["metadata"]["name"]: [
                    {
                        "name": c["name"],
                        "image": c.get("image"),
                        "image_id": c.get("imageID"),
                    }
                    for c in p.get("status", {}).get("initContainerStatuses", [])
                ]
                for p in pods["items"]
            },
        }

    def _check_prerequisites(self) -> None:
        for command_name in ("kubectl", "helm"):
            if not shutil.which(command_name):
                raise UserFacingError(
                    f"Required command not found: {command_name}. "
                    "Install it and make sure it is available on PATH."
                )
        if not self.paths.warnet_binary.exists() and not shutil.which(
            str(self.paths.warnet_binary)
        ):
            raise UserFacingError(
                f"Warnet executable not found at {self.paths.warnet_binary}. "
                "Activate the repository .venv and install Warnet with: "
                "python -m pip install -e warnet"
            )
        result = subprocess.run(
            ["kubectl", "cluster-info", "--request-timeout=5s"],
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        if result.returncode != 0:
            details = (result.stderr or result.stdout).strip()
            raise UserFacingError(
                "Kubernetes cluster is not reachable from the current kube-context.\n\n"
                "Common fixes:\n"
                "- If you use Minikube: minikube start\n"
                "- If you use Kind: kind get clusters, then export/use the right kubeconfig\n"
                "- Check the active context: kubectl config current-context\n"
                "- Verify access: kubectl cluster-info\n\n"
                f"kubectl said:\n{details}"
            )

    def _check_local_images(self) -> None:
        """Local lab images cannot be pulled from Docker Hub; check before deploying."""
        nodes = json.loads(self.commands.output("kubectl", "get", "nodes", "-o", "json"))
        required = ["bip324-traffic-lab-torrent:2.0.11"]
        if self.bitcoin_image.startswith("bip324-traffic-lab-bitcoin:"):
            required.append(self.bitcoin_image)
        missing = []
        for node in nodes["items"]:
            available = {
                name.removeprefix("docker.io/library/").removeprefix("docker.io/")
                for entry in node.get("status", {}).get("images", [])
                for name in entry.get("names", [])
            }
            # Kubelet's image list is delayed and capped; Minikube has an exact inventory.
            profile = node["metadata"].get("labels", {}).get("minikube.k8s.io/name")
            if len(nodes["items"]) == 1 and profile and shutil.which("minikube"):
                inventory = self.commands.output("minikube", "-p", profile, "image", "ls")
                available = {
                    name.strip().removeprefix("docker.io/library/").removeprefix("docker.io/")
                    for name in inventory.splitlines()
                }
            for image in required:
                if image not in available:
                    missing.append(f"{node['metadata']['name']}: {image}")
        if not nodes["items"] or missing:
            raise UserFacingError(
                "Local lab images are missing from the Kubernetes nodes (host Docker images "
                "alone are not sufficient):\n"
                + "\n".join(missing)
                + "\nBuild and load them before collecting data. See docs/runbook-pt.md, "
                "section 2. For Minikube, run minikube image load IMAGE for each image "
                "above using the profile selected by your kube-context."
            )

    @staticmethod
    def _generate_seed() -> str:
        return secrets.token_hex(16)

    def _derive_seed(self, component: str) -> str:
        return hashlib.sha256(f"{self.random_seed}:{component}".encode("utf-8")).hexdigest()

    def _component_seeds(self) -> dict[str, str]:
        return {"bitcoin-traffic": self._derive_seed("bitcoin-traffic")}

    def _create_run_directory(self) -> Path:
        run_id = time.strftime("%Y%m%d%H%M%S") + "-" + uuid.uuid4().hex[:8]
        run_directory = self.paths.results_root / f"run-{run_id}"
        run_directory.mkdir(parents=True, exist_ok=False)
        return run_directory

    def _write_metadata(self, status: str) -> None:
        metadata = {
            "status": status,
            "experiment_version": 2,
            "source_signature": self.configuration_signature,
            "batch_configuration": {
                "block_profile": self.block_profile,
                "noise_profile": self.noise_profile,
                "timing_profile": self.timing_profile,
                "bitcoin_image": self.bitcoin_image,
                "coverage_profile": self.coverage_profile,
                "node_start_profile": self.node_start_profile,
                "steady_state_coverage": self.steady_state_coverage,
                **(
                    {"activity_profile": self.activity_profile}
                    if self.activity_profile != "legacy"
                    else {}
                ),
                **(
                    {"network_profile": self.network_profile}
                    if self.network_profile != "legacy"
                    else {}
                ),
            },
            "network_profile": self.network_profile,
            "shared_network_conditions": self.shared_network_conditions,
            "capture_quality": self.capture_quality,
            "capture_started_at": self.capture_started_at,
            "capture_ended_at": self.capture_ended_at,
            "runtime_provenance": self.runtime_provenance,
            "decoy_packets": self.decoy_packets,
            "p2p_port_mode": self.p2p_port_mode,
            "activity_profile": self.activity_profile,
            "dataset_purpose": self.dataset_purpose,
            "observation_scope": "full laboratory bridge, all protocols, no Bitcoin filter",
            "observer_limitation": "Global lab visibility exceeds a typical ISP vantage; not a calibrated ISP model.",
            "run_directory": str(self.run_directory),
            "run_started_at": self.run_started_at,
            "metadata_written_at": datetime.now(UTC).isoformat(),
            "duration_minutes": self.duration_minutes,
            "delayed_bitcoin_nodes": list(BitcoinTrafficGenerator.delayed_node_names),
            "delayed_bitcoin_join_after_seconds": None,
            "initial_sync_and_funding": (
                (
                    "warm nodes locally preloaded before peering; cold-node IBD "
                    + ("during measurement" if self.coverage_profile else "before measurement")
                )
                if self.node_start_profile == "mixed"
                else "initial setup before measurement; optional delayed catch-up"
            ),
            "bitcoin_node_startup": self.bitcoin_startup,
            "bitcoin_traffic_profiles": BitcoinTrafficGenerator.profile_metadata(),
            "bitcoin_transaction_workload": self.bitcoin_transaction_workload,
            "bitcoin_topology_profile": {
                "name": "sparse-mixed-reachability",
                "initial_edges": [
                    list(edge) for edge in BitcoinTrafficGenerator.initial_topology_edges
                ],
                "delayed_edges": [
                    list(edge) for edge in BitcoinTrafficGenerator.delayed_topology_edges
                ],
                "unreachable_from_inbound_peers": ["tank-0005"],
                "note": "Topology drives the lab only and is not consumed by passive detection.",
            },
            "bitcoin_network_conditions": self.bitcoin_network_conditions
            or {
                name: {**condition, "applied": None}
                for name, condition in BitcoinTrafficGenerator.configured_network_conditions.items()
            },
            "bitcoin_timing_profile": {
                "transaction_interval_seconds": "uniform[2.0, 9.0]",
                "name": self.timing_profile,
                "block_interval_distribution": (
                    "uniform" if self.timing_profile == "spaced" else "exponential"
                ),
                "block_interval_range_seconds": (
                    [120, 180] if self.timing_profile == "spaced" else None
                ),
                "block_interval_mean_seconds": {
                    "mainnet": 600,
                    "spaced": 150,
                    "accelerated": 17,
                }[self.timing_profile],
                "block_load_arrivals": "distributed exponential arrivals, independently of mining",
                "load_transaction_outputs": "uniform[configured maximum / 4, configured maximum]",
                "note": "Configured timing; RPC execution can delay realized events. See block-events.jsonl.",
                "jitter_seed": self._derive_seed("bitcoin-traffic"),
            },
            "bitcoin_connection_churn": self.bitcoin_connection_churn,
            "noise_profile": {
                "name": self.noise_profile,
                **self.noise_profiles[self.noise_profile],
                "note": "Configured background load, not a measured Internet traffic mix.",
            },
            "bitcoin_block_load_profile": {
                "name": self.block_profile,
                **BitcoinTrafficGenerator.block_profile_metadata(self.block_profile),
            },
            "passive_capture_profile": {
                "pcap": "isp-capture.pcap",
                "interface": "bridge",
                "snaplen_bytes": 256,
                "timestamp_precision": "nanoseconds",
                "buffer_size_kib": 4096,
                "offload_state_artifact": "capture-environment.txt",
                "packet_loss_artifact": "tcpdump-stats.log",
                "graceful_stop_before_copy": True,
                "tcp_ip_fingerprint_fields": [
                    "ip_version",
                    "ip_ttl_or_ipv6_hop_limit",
                    "ipv4_fragment_flags",
                    "tcp_window_size",
                    "tcp_mss",
                    "tcp_window_scale",
                    "tcp_sack_permitted",
                    "tcp_timestamp_present",
                    "tcp_options_order",
                    "tcp_sequence_number",
                    "tcp_ack_number",
                    "tcp_retransmission_overlap",
                ],
                "analysis_role": (
                    "Complementary passive context for grouping prediction quality by "
                    "visible TCP/IP stack signature; not validation ground truth."
                ),
            },
            "namespace": self.namespace,
            "seed": self.seed,
            "random_seed": self.random_seed,
            "component_seeds": self._component_seeds(),
            "noise_seed_base": hashlib.sha256(self.random_seed.encode()).hexdigest(),
            "noise_seed_derivation": "SHA256(top-level seed), then per-script/client suffixes in deployment templates",
            "bitcoin_node_p2p_addresses": self.bitcoin_node_addresses,
            "bitcoin_node_image": {
                "repository": self.bitcoin_image.rsplit(":", 1)[0],
                "tag": self.bitcoin_image.rsplit(":", 1)[1],
            },
            "reproducibility_note": (
                "The seed fixes generated payloads, transaction amounts, and configured "
                "noise choices. Kubernetes scheduling and packet timing can still change "
                "the exact byte-for-byte PCAP."
            ),
            "startup_order": [
                "noise-generator-pods",
                "initial-bitcoin-nodes",
                "bitcoin-traffic",
                "obfs4-traffic-after-bitcoin-ready",
                "all-bitcoin-nodes-funded-and-synchronized",
                "noise-application-success-gate",
                "isp-sniffer",
                (
                    "transient-bitcoin-connections"
                    if self.connection_churn
                    else "no-connection-churn"
                ),
            ],
            "tools": {
                "warnet_binary": str(self.paths.warnet_binary),
                "simulation_root": str(self.paths.simulation_root),
            },
        }
        (self.run_directory / "metadata.json").write_text(
            json.dumps(metadata, indent=2, sort_keys=True),
            encoding="utf-8",
        )

    def _deploy_network(self) -> None:
        deployment = self.run_directory / "deployment"
        deployment.mkdir()
        for name in ("network.yaml", "node-defaults.yaml"):
            shutil.copy2(self.paths.simulation_root / name, deployment / name)
        shutil.copytree(self.paths.simulation_root / "deploy/hooks", deployment / "plugins")
        for component, hook in (
            ("noise", "noise-generator"),
            ("capture", "isp-sniffer"),
        ):
            shutil.copytree(
                self.paths.simulation_root / "deploy" / component,
                deployment / "plugins" / hook / "charts" / hook,
            )
        shutil.copy2(
            Path(__file__).with_name("network.py"),
            deployment / "plugins/noise-generator/lab_netem.py",
        )
        defaults = deployment / "node-defaults.yaml"
        repository, tag = self.bitcoin_image.rsplit(":", 1)
        text = defaults.read_text()
        text = text.replace(
            "repository: bip324-traffic-lab-bitcoin",
            f"repository: {json.dumps(repository)}",
        )
        text = text.replace('tag: "31.99.0-baseline"', f"tag: {json.dumps(tag)}")
        text = text.replace(
            "  v2transport=1",
            "  v2transport=1\n  port=" + ("0" if self.p2p_port_mode == "randomized" else "18444"),
        )
        defaults.write_text(text)
        if self.decoy_packets:
            defaults.write_text(
                defaults.read_text().replace(
                    "  v2transport=1",
                    f"  v2transport=1\n  v2transportdecoypackets={self.decoy_packets}",
                )
            )
        if self.steady_state_coverage:
            network = deployment / "network.yaml"
            marker = "      uacomment=bip324-lab-traffic-a"
            config = network.read_text()
            if config.count(marker) != 1:
                raise UserFacingError("Cannot identify the coverage receiver configuration")
            network.write_text(
                config.replace(marker, marker + "\n      prune=1\n      fastprune=1")
            )
        if self.network_profile == "shared-delay-v1":
            import yaml

            network = deployment / "network.yaml"
            document = yaml.safe_load(network.read_text())
            network.write_text(
                yaml.safe_dump(
                    NETEM.shape_bitcoin_network(document, self.random_seed),
                    sort_keys=False,
                )
            )
        # Freeze source hashes alongside the exact configs copied for this run.
        manifest = {
            str(path.relative_to(self.paths.simulation_root)): hashlib.sha256(
                path.read_bytes()
            ).hexdigest()
            for path in source_files(self.paths.simulation_root)
        }
        (self.run_directory / "source-sha256.json").write_text(json.dumps(manifest, indent=2))
        self.commands.run(
            self.paths.warnet_binary,
            "deploy",
            deployment,
            "--namespace",
            self.namespace,
            env={
                "BIP324_TRAFFIC_LAB_SEED": self.random_seed,
                "BIP324_TRAFFIC_LAB_RUN_DIR": str(self.run_directory),
                "BIP324_TRAFFIC_LAB_NOISE_PROFILE": self.noise_profile,
                "BIP324_TRAFFIC_LAB_NETWORK_PROFILE": self.network_profile,
            },
        )

    def _validate_shared_network_conditions(self):
        """Every application pod must confirm the same role-independent shaping policy."""
        pods = [
            pod
            for pod in self._pods()["items"]
            if pod["metadata"]["name"] in BitcoinTrafficGenerator.node_names
            or pod["metadata"].get("labels", {}).get("app") == "noise-generator"
        ]
        names = {p["metadata"]["name"] for p in pods}
        if not set(BitcoinTrafficGenerator.node_names).issubset(names):
            raise UserFacingError("Missing Bitcoin pods while validating shared network conditions")
        if not any(p["metadata"].get("labels", {}).get("app") == "noise-generator" for p in pods):
            raise UserFacingError(
                "Missing background pods while validating shared network conditions"
            )
        for pod in pods:
            name = pod["metadata"]["name"]
            output = self.commands.output(
                "kubectl",
                "-n",
                self.namespace,
                "logs",
                name,
                "--container",
                "latency-shaper",
            )
            expected = NETEM.conditions(self.random_seed, name)
            applied = (
                "[netem] applied profile=shared-delay-v1" in output
                and f"delay={expected['delay_ms']}ms jitter={expected['jitter_ms']}ms" in output
                and "qdisc netem" in output
            )
            self.shared_network_conditions[name] = {
                **expected,
                "applied": applied,
                "sidecar_output": output,
            }
            if not applied:
                raise UserFacingError(
                    f"Network shaping not confirmed on {name}; refusing to capture"
                )

    def _wait_for_scenario_ready(self) -> None:
        tank_pods = [f"pod/{name}" for name in BitcoinTrafficGenerator.node_names]
        try:
            self.commands.run(
                "kubectl",
                "-n",
                self.namespace,
                "wait",
                *tank_pods,
                "--for=condition=Ready",
                "--timeout=4m",
            )
            self.commands.run(
                "kubectl",
                "-n",
                self.namespace,
                "wait",
                "pod",
                "-l",
                "app=noise-generator",
                "--for=condition=Ready",
                "--timeout=4m",
            )
        except subprocess.CalledProcessError as exception:
            raise UserFacingError(
                "The Warnet scenario did not become ready. "
                "See network-startup-diagnostics.txt in the run directory."
            ) from exception

    def _start_obfs4_noise(self) -> None:
        pod_names = self.commands.output(
            "kubectl",
            "-n",
            self.namespace,
            "get",
            "pod",
            "-l",
            "app=noise-generator,role=obfs4-client",
            "-o",
            "jsonpath={.items[*].metadata.name}",
        )
        if not pod_names:
            raise UserFacingError("The obfs4 noise client pod was not found.")
        for pod_name in pod_names.split():
            self.commands.run(
                "kubectl",
                "-n",
                self.namespace,
                "exec",
                pod_name,
                "--",
                "touch",
                "/traffic-control/start",
            )
        print(f"[run] started {len(pod_names.split())} obfs4-shaped clients after Bitcoin setup")

    def _write_network_diagnostics(self) -> None:
        diagnostics = self.commands.combined_output(
            "kubectl", "-n", self.namespace, "get", "pods", "-o", "wide"
        )
        diagnostics += "\n\n"
        diagnostics += self.commands.combined_output(
            "kubectl", "-n", self.namespace, "get", "events", "--sort-by=.lastTimestamp"
        )
        (self.run_directory / "network-startup-diagnostics.txt").write_text(
            diagnostics, encoding="utf-8"
        )

    def _run_capture_window(self, traffic_generator: BitcoinTrafficGenerator) -> None:
        print(f"[run] simulation running for {self.duration_minutes} minutes")
        try:
            traffic_generator.run_until(time.time() + self.duration_minutes * 60)
        finally:
            self.bitcoin_connection_churn = traffic_generator.connection_churn_metadata()

    def _collect_results(self, sniffer_pod: str) -> None:
        errors = []
        try:
            (self.run_directory / "pods.json").write_text(json.dumps(self._pods(), indent=2))
            self._write_pod_ip_map()
        except Exception as error:
            errors.append(str(error))
        artifacts = [
            (sniffer_pod, f"/captures/{name}", name)
            for name in (
                "isp-capture.pcap",
                "tcpdump-stats.log",
                "capture-environment.txt",
            )
        ]
        artifacts += [
            (name, "/root/.bitcoin/regtest/debug.log", f"{name}-debug.log")
            for name in BitcoinTrafficGenerator.node_names
        ]
        for pod, source, name in artifacts:
            try:
                self._copy_from_pod(pod, source, self.run_directory / name)
            except Exception as error:
                errors.append(f"{name}: {error}")
        try:
            self._collect_noise_logs()
        except Exception as error:
            errors.append(str(error))
        if errors:
            raise UserFacingError("Artifact collection failed: " + "; ".join(errors))

    def _collect_noise_logs(self) -> None:
        pod_names = self._kubectl_output(
            "get",
            "pods",
            "-l",
            "app=noise-generator",
            "-o",
            "jsonpath={.items[*].metadata.name}",
            check=False,
        )
        for pod_name in pod_names.split():
            output = self.commands.combined_output(
                "kubectl",
                "-n",
                self.namespace,
                "logs",
                pod_name,
                "--all-containers=true",
            )
            (self.run_directory / f"{pod_name}.log").write_text(output, encoding="utf-8")

    def _stop_packet_capture(self, sniffer_pod: str) -> None:
        self.commands.run(
            "kubectl",
            "-n",
            self.namespace,
            "exec",
            sniffer_pod,
            "--",
            "sh",
            "-c",
            "pkill -2 tcpdump 2>/dev/null || true; "
            "for i in $(seq 1 50); do "
            "test -f /captures/capture-complete && exit 0; sleep 0.1; "
            "done; exit 1",
            check=True,
        )

    def _write_pod_ip_map(self) -> None:
        pod_table = self.commands.output(
            "kubectl",
            "-n",
            self.namespace,
            "get",
            "pods",
            "-o",
            "wide",
        )
        service_table = self.commands.output(
            "kubectl",
            "-n",
            self.namespace,
            "get",
            "services",
            "-o",
            "wide",
        )
        ip_map = self.run_directory / "ip-map.txt"
        bitcoin_addresses = json.dumps(
            self.bitcoin_node_addresses,
            indent=2,
            sort_keys=True,
        )
        ip_map.write_text(
            (
                f"PODS\n{pod_table}\n\n"
                f"SERVICES\n{service_table}\n\n"
                f"BITCOIN RANDOMIZED P2P ADDRESSES\n{bitcoin_addresses}\n"
            ),
            encoding="utf-8",
        )

    def _tank_pods(self) -> list[str]:
        pod_names = self._kubectl_output(
            "get",
            "pods",
            "-o",
            "jsonpath={.items[*].metadata.name}",
        )
        return [pod_name for pod_name in pod_names.split() if pod_name.startswith("tank-")]

    def _copy_from_pod(self, pod_name: str, source_path: str, destination_path: Path) -> None:
        self.commands.run(
            "kubectl",
            "cp",
            f"{self.namespace}/{pod_name}:{source_path}",
            destination_path,
            check=True,
        )

    def _stop_network(self) -> None:
        if self._owns_namespace:
            self.commands.run(
                "kubectl",
                "delete",
                "namespace",
                self.namespace,
                "--wait=true",
                "--timeout=60s",
            )
            self._owns_namespace = False

    def _kubectl_output(self, *arguments: str, check: bool = True) -> str:
        return self.commands.output("kubectl", "-n", self.namespace, *arguments, check=check)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run the BIP324 traffic lab and collect artifacts."
    )
    parser.add_argument("duration_minutes", nargs="?", default=10, type=int)
    parser.add_argument(
        "--namespace",
        default=None,
        help="New namespace only; default is a unique per-run namespace.",
    )
    parser.add_argument(
        "--seed",
        default=None,
        help="Seed to reproduce deterministic payloads and pseudo-random simulation choices.",
    )
    parser.add_argument(
        "--output-dir",
        default=None,
        help="Directory where run-* artifacts are written. Defaults to bip324-traffic-lab/results.",
    )
    parser.add_argument(
        "--block-profile",
        choices=tuple(BitcoinTrafficGenerator.block_load_profiles),
        default="medium",
        help="Synthetic transaction workload distributed throughout the capture.",
    )
    parser.add_argument(
        "--connection-churn",
        action="store_true",
        help="Create and close additional Bitcoin connections with varied lifetimes.",
    )
    parser.add_argument("--churn-min-interval", type=float, default=None)
    parser.add_argument("--churn-max-interval", type=float, default=None)
    parser.add_argument("--churn-max-active", type=int, default=3)
    parser.add_argument(
        "--noise-profile",
        choices=tuple(SimulationRunner.noise_profiles),
        default="background-heavy",
        help="Configured background load; not a measured Internet traffic proportion.",
    )
    parser.add_argument(
        "--timing-profile",
        choices=("accelerated", "spaced", "mainnet"),
        default="accelerated",
    )
    parser.add_argument(
        "--random-seed",
        help="Actual random experiment seed; --seed remains its readable run label.",
    )
    parser.add_argument("--activity-profile", choices=("legacy", "varied-v1"), default="legacy")
    parser.add_argument(
        "--network-profile",
        choices=NETEM.PROFILES,
        default="legacy",
        help="shared-delay-v1 assigns seeded delay/jitter to every Bitcoin and noise pod.",
    )
    parser.add_argument(
        "--coverage-profile",
        action="store_true",
        help="Join lagging v2 nodes during measurement to include full-block catch-up traffic.",
    )
    parser.add_argument(
        "--node-start-profile",
        choices=("fresh", "mixed"),
        default="fresh",
        help="mixed locally preloads three nodes before peering; two start from genesis.",
    )
    parser.add_argument(
        "--steady-state-coverage",
        action="store_true",
        help="Controlled historical full-block requests on mature v2 connections.",
    )
    parser.add_argument("--warmup-timeout", type=int, default=600)
    parser.add_argument(
        "--decoy-packets",
        type=int,
        default=0,
        help="Opt-in custom defense experiment; baseline uses no custom decoy option.",
    )
    parser.add_argument("--bitcoin-image", default="bip324-traffic-lab-bitcoin:31.99.0-baseline")
    parser.add_argument("--p2p-port-mode", choices=("fixed", "randomized"), default="fixed")
    parser.add_argument(
        "--dataset-purpose",
        choices=("training", "validation-only", "diagnostic"),
        default="training",
    )
    args = parser.parse_args()
    if args.steady_state_coverage and (
        args.node_start_profile != "mixed" or args.duration_minutes < 10
    ):
        parser.error("steady-state coverage requires --node-start-profile mixed and duration >= 10")
    if args.p2p_port_mode == "randomized" and args.dataset_purpose != "validation-only":
        parser.error("--p2p-port-mode randomized requires --dataset-purpose validation-only")
    if args.churn_min_interval is None:
        args.churn_min_interval = 4.0 if args.timing_profile == "accelerated" else 60.0
    if args.churn_max_interval is None:
        args.churn_max_interval = 15.0 if args.timing_profile == "accelerated" else 600.0
    if args.warmup_timeout <= 0 or args.decoy_packets < 0:
        parser.error("warmup timeout must be positive and decoy packets nonnegative")
    if args.duration_minutes <= 0:
        parser.error("duration_minutes must be greater than zero")
    if args.churn_min_interval <= 0:
        parser.error("--churn-min-interval must be greater than zero")
    if args.churn_max_interval < args.churn_min_interval:
        parser.error("--churn-max-interval must be greater than or equal to the minimum")
    if args.churn_max_active <= 0:
        parser.error("--churn-max-active must be greater than zero")
    return args


def main() -> None:
    args = parse_args()
    runner = SimulationRunner(
        duration_minutes=args.duration_minutes,
        namespace=args.namespace,
        paths=SimulationPaths.from_script_location(args.output_dir),
        seed=args.seed,
        block_profile=args.block_profile,
        connection_churn=args.connection_churn,
        churn_min_interval=args.churn_min_interval,
        churn_max_interval=args.churn_max_interval,
        churn_max_active=args.churn_max_active,
        noise_profile=args.noise_profile,
        timing_profile=args.timing_profile,
        coverage_profile=args.coverage_profile,
        node_start_profile=args.node_start_profile,
        steady_state_coverage=args.steady_state_coverage,
        random_seed=args.random_seed,
        network_profile=args.network_profile,
        activity_profile=args.activity_profile,
        warmup_timeout=args.warmup_timeout,
        decoy_packets=args.decoy_packets,
        bitcoin_image=args.bitcoin_image,
        p2p_port_mode=args.p2p_port_mode,
        dataset_purpose=args.dataset_purpose,
    )
    try:
        runner.run()
    except UserFacingError as exception:
        print(f"[error] {exception}", file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
