"""Bitcoin Core RPC adapter; wallet transactions use confirmed inputs."""

from __future__ import annotations
import json
import subprocess
import time
from .process import CommandRunner
from .errors import UserFacingError


class BitcoinNode:
    default_regtest_p2p_port = 18444
    settings_path = "/root/.bitcoin/regtest/settings.json"

    def __init__(self, pod_name: str, namespace: str, commands: CommandRunner):
        self.pod_name = pod_name
        self.namespace = namespace
        self.commands = commands
        self._pod_ip: str | None = None
        self._p2p_port: int | None = None
        self._p2p_port_source = "default-regtest"
        self.fee_shortfall_recoveries = 0

    def exec(self, *arguments: str, check: bool = True) -> str:
        return self.commands.output(
            "kubectl",
            "-n",
            self.namespace,
            "exec",
            self.pod_name,
            "--container",
            "bitcoincore",
            "--",
            *arguments,
            check=check,
        )

    def cli(self, *arguments: str, check: bool = True) -> str:
        return self.exec("bitcoin-cli", *arguments, check=check)

    def exec_input(self, *arguments, input_text):
        return self.commands.input_output(
            "kubectl",
            "-n",
            self.namespace,
            "exec",
            "-i",
            self.pod_name,
            "--container",
            "bitcoincore",
            "--",
            *arguments,
            input_text=input_text,
        )

    def wallet_cli(self, *arguments: str, check: bool = True) -> str:
        return self.cli("-rpcwallet=traffic", *arguments, check=check)

    def wait_until_rpc_ready(self) -> None:
        for _ in range(90):
            if self.cli("getblockchaininfo", check=False):
                return
            time.sleep(2)
        raise RuntimeError(f"{self.pod_name} RPC did not become ready")

    def create_wallet(self) -> None:
        self.cli("-named", "createwallet", "wallet_name=traffic", check=False)
        self.cli("loadwallet", "traffic", check=False)

    def pod_ip(self) -> str:
        if self._pod_ip:
            return self._pod_ip
        for _ in range(30):
            pod_ip = self.commands.output(
                "kubectl",
                "-n",
                self.namespace,
                "get",
                "pod",
                self.pod_name,
                "-o",
                "jsonpath={.status.podIP}",
                check=False,
            )
            if pod_ip:
                self._pod_ip = pod_ip
                return pod_ip
            time.sleep(1)
        raise RuntimeError(f"{self.pod_name} has no Kubernetes pod IP")

    def p2p_port(self) -> int:
        if self._p2p_port is None:
            randomized_port = self._read_randomized_p2p_port()
            if randomized_port:
                self._p2p_port = randomized_port
                self._p2p_port_source = "settings.json randomizedp2pport"
            else:
                self._p2p_port = self.default_regtest_p2p_port
        return self._p2p_port

    def p2p_address(self) -> str:
        return f"{self.pod_ip()}:{self.p2p_port()}"

    def add_peer(self, peer: "BitcoinNode") -> None:
        self.cli("addnode", peer.p2p_address(), "onetry", check=False)

    def add_transient_connection(
        self,
        peer: "BitcoinNode",
        connection_type: str,
        use_v2_transport: bool,
    ) -> None:
        self.cli(
            "addconnection",
            peer.p2p_address(),
            connection_type,
            "true" if use_v2_transport else "false",
        )

    def peer_info(self) -> list[dict[str, object]]:
        raw_info = self.cli("getpeerinfo", check=False)
        if not raw_info:
            return []
        try:
            parsed = json.loads(raw_info)
        except json.JSONDecodeError:
            return []
        return parsed if isinstance(parsed, list) else []

    def has_outbound_connection_to(self, peer: "BitcoinNode") -> bool:
        return self.outbound_connection_to(peer) is not None

    def outbound_connection_to(self, peer: "BitcoinNode") -> dict[str, object] | None:
        address = peer.p2p_address()
        return next(
            (
                info
                for info in self.peer_info()
                if info.get("addr") == address and not info.get("inbound", False)
            ),
            None,
        )

    def disconnect_peer(self, peer: "BitcoinNode") -> None:
        self.cli("disconnectnode", peer.p2p_address(), check=False)

    def outbound_peer_addresses(self) -> set[str]:
        return {
            str(info["addr"])
            for info in self.peer_info()
            if info.get("addr") and not info.get("inbound", False)
        }

    def _read_randomized_p2p_port(self) -> int | None:
        raw_settings = self.exec(
            "sh",
            "-c",
            f"cat {self.settings_path} 2>/dev/null || true",
            check=False,
        )
        if not raw_settings:
            return None
        try:
            settings = json.loads(raw_settings)
            port = settings.get("randomizedp2pport") if isinstance(settings, dict) else None
        except (TypeError, ValueError, json.JSONDecodeError):
            return None
        return int(port) if port else None

    def connection_info(self) -> dict[str, str | int]:
        return {
            "pod_ip": self.pod_ip(),
            "p2p_port": self.p2p_port(),
            "p2p_port_source": self._p2p_port_source,
            "p2p_address": self.p2p_address(),
        }

    def block_count(self) -> int:
        return int(self.cli("getblockcount"))

    def balance(self) -> float:
        return float(self.wallet_cli("getbalance", check=False) or 0)

    def new_address(self) -> str:
        return self.wallet_cli("getnewaddress")

    def new_addresses(self, count: int) -> list[str]:
        """Allocate wallet addresses in one pod exec instead of thousands."""
        if count <= 0:
            raise ValueError("address count must be positive")
        output = self.exec(
            "sh",
            "-c",
            'set -eu; i=0; while [ "$i" -lt "$1" ]; do '
            "bitcoin-cli -rpcwallet=traffic getnewaddress; i=$((i + 1)); done",
            "lab-addresses",
            str(count),
        )
        addresses = output.splitlines()
        if len(addresses) != count or len(set(addresses)) != count:
            raise UserFacingError(f"{self.pod_name}: incomplete or duplicate wallet addresses")
        return addresses

    def generate_blocks(self, block_count: int) -> None:
        self.cli("generatetoaddress", str(block_count), self.new_address())

    def send_to(self, address: str, amount: float) -> str:
        return self.wallet_cli("sendtoaddress", address, f"{amount:.8f}")

    def send_many(self, outputs: dict[str, float]) -> str:
        formatted_outputs = {address: round(amount, 8) for address, amount in outputs.items()}
        # sendmany's minconf argument is an ignored compatibility placeholder.
        # send actually enforces it, preventing chains of unconfirmed change
        # from exhausting ancestor/cluster limits during long block intervals.
        arguments = (
            "-named",
            "send",
            "outputs=" + json.dumps(formatted_outputs, sort_keys=True),
        )
        recovered = False
        try:
            raw_response = self.wallet_cli(*arguments, 'options={"minconf":1,"add_to_wallet":true}')
        except subprocess.CalledProcessError as exception:
            detail = exception.stderr or exception.stdout or ""
            if (
                exception.returncode != 4
                or "Internal bug detected: Fee needed > fee paid" not in detail
            ):
                raise
            # The pinned Core build can underestimate fees at 252 recipients:
            # adding change crosses the CompactSize output-count boundary.
            # Its subtract-fee path recalculates the final fee exactly. Retry
            # ONLY this explicit pre-broadcast wallet error, once, distributing
            # the fee across recipients so small load outputs stay above dust.
            # Keep every recipient, confirmed-only inputs and the mining policy.
            options = {
                "minconf": 1,
                "add_to_wallet": True,
                "subtract_fee_from_outputs": list(range(len(formatted_outputs))),
            }
            raw_response = self.wallet_cli(*arguments, "options=" + json.dumps(options))
            recovered = True
        response = json.loads(raw_response)
        if response.get("complete") is not True or not response.get("txid"):
            raise UserFacingError(
                f"{self.pod_name}: payment was not signed and broadcast: {response}"
            )
        if recovered:
            self.fee_shortfall_recoveries += 1
            print(
                f"[run] recovered wallet fee shortfall on {self.pod_name}: "
                f"{len(formatted_outputs)} recipients, fee deducted across outputs",
                flush=True,
            )
        return str(response["txid"])
