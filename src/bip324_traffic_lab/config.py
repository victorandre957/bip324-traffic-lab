"""Repository paths and Bitcoin workload configuration."""

from __future__ import annotations
import shutil
from pathlib import Path
from dataclasses import dataclass


@dataclass(frozen=True)
class SimulationPaths:
    repository_root: Path
    simulation_root: Path
    results_root: Path
    warnet_binary: Path

    @classmethod
    def from_script_location(cls, results_root: str | Path | None = None) -> "SimulationPaths":
        simulation_root = Path(__file__).resolve().parents[2]
        repository_root = simulation_root.parent
        resolved_results_root = (
            Path(results_root).expanduser().resolve()
            if results_root
            else simulation_root / "results"
        )
        return cls(
            repository_root=repository_root,
            simulation_root=simulation_root,
            results_root=resolved_results_root,
            warnet_binary=cls._warnet_binary(repository_root),
        )

    @staticmethod
    def _warnet_binary(repository_root: Path) -> Path:
        from_path = shutil.which("warnet")
        if from_path:
            return Path(from_path)
        return repository_root / ".venv" / "bin" / "warnet"


@dataclass(frozen=True)
class NodeTrafficProfile:
    role: str
    tx_probability: float
    output_choices: tuple[int, ...]
    amount_min: float
    amount_max: float

    def metadata(self) -> dict[str, object]:
        return {
            "role": self.role,
            "tx_probability": self.tx_probability,
            "output_choices": list(self.output_choices),
            "amount_min": self.amount_min,
            "amount_max": self.amount_max,
        }


@dataclass(frozen=True)
class BlockLoadProfile:
    transactions_per_block: int
    outputs_per_transaction: int
    output_amount: float

    def metadata(self) -> dict[str, object]:
        estimated_vbytes = self.transactions_per_block * (110 + 31 * self.outputs_per_transaction)
        return {
            "transactions_per_block": self.transactions_per_block,
            "outputs_per_transaction": self.outputs_per_transaction,
            "output_amount_btc": self.output_amount,
            "estimated_payload_bytes": estimated_vbytes,
            "note": (
                "Nominal maximum transaction payload at the configured arrival rate; "
                "no observed block size is guaranteed."
            ),
        }


@dataclass(frozen=True)
class ConnectionLifetimeProfile:
    name: str
    minimum_seconds: float
    maximum_seconds: float
    weight: float

    def metadata(self) -> dict[str, float | str]:
        return {
            "name": self.name,
            "minimum_seconds": self.minimum_seconds,
            "maximum_seconds": self.maximum_seconds,
            "weight": self.weight,
        }


@dataclass
class ActiveConnection:
    session_id: str
    source: "BitcoinNode"
    target: "BitcoinNode"
    lifetime_profile: str
    connection_type: str
    requested_transport: str
    connected_at: float
    disconnect_at: float
    peer_id: int | None
    transport_protocol: str | None
    local_address: str | None
