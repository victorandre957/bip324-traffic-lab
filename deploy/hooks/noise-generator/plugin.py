#!/usr/bin/env python3

import json
import os
import shlex
import shutil
import subprocess
import importlib.util
from dataclasses import dataclass
from pathlib import Path

import click
from warnet.process import run_command

PLUGIN_DIR_TAG = "plugin_dir"
CHART_NAME = "noise-generator"
NOISE_PROFILES = {
    "baseline": {"client.count": 1, "httpsClient.count": 1, "obfs4Client.count": 1},
    "background-heavy": {
        "client.count": 4,
        "httpsClient.count": 16,
        "obfs4Client.count": 2,
    },
}


@dataclass(frozen=True)
class HelmRelease:
    chart_name: str
    chart_path: Path
    namespace: str
    release_name: str

    @classmethod
    def create(cls, chart_name: str, chart_path: Path, namespace: str) -> "HelmRelease":
        return cls(
            chart_name=chart_name,
            chart_path=chart_path,
            namespace=namespace,
            release_name=chart_name,
        )

    def install_command(
        self,
        seed: str | None = None,
        noise_profile: str = "baseline",
        network_profile: str = "legacy",
    ) -> str:
        arguments = [
            "helm",
            "upgrade",
            "--install",
            self.release_name,
            str(self.chart_path),
            "--namespace",
            self.namespace,
            "--wait",
            "--timeout",
            "10m",
            "--set",
            f"namespace={self.namespace}",
        ]
        if seed:
            import hashlib

            arguments.extend(
                [
                    "--set-string",
                    "simulation.seed=" + hashlib.sha256(seed.encode()).hexdigest(),
                ]
            )
        for key, value in NOISE_PROFILES[noise_profile].items():
            arguments.extend(["--set", f"{key}={value}"])
        if network_profile not in {"legacy", "shared-delay-v1"}:
            raise ValueError(f"unknown network profile: {network_profile}")
        return shlex.join(arguments)

    def shaped_chart(self, seed, noise_profile, run_directory):
        """Freeze rendered YAML, avoiding incompatible Helm 3/4 post-renderer APIs."""
        import yaml

        spec = importlib.util.spec_from_file_location(
            "noise_lab_netem",
            (
                Path(__file__).with_name("lab_netem.py")
                if Path(__file__).with_name("lab_netem.py").exists()
                else Path(__file__).resolve().parents[3] / "src/bip324_traffic_lab/network.py"
            ),
        )
        netem = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(netem)
        command = shlex.split(self.install_command(seed, noise_profile))
        # Retain exactly the same values/namespace used by install, minus waits.
        arguments = command[5:]
        arguments.remove("--wait")
        timeout = arguments.index("--timeout")
        del arguments[timeout : timeout + 2]
        try:
            rendered = subprocess.run(
                [
                    "helm",
                    "template",
                    self.release_name,
                    str(self.chart_path),
                    *arguments,
                ],
                check=True,
                capture_output=True,
                text=True,
            ).stdout
        except subprocess.CalledProcessError as exc:
            raise RuntimeError(f"Could not render shared-delay noise chart: {exc.stderr}") from exc
        documents = netem.shape_noise_documents(list(yaml.safe_load_all(rendered)), seed)
        target = Path(run_directory) / "deployment" / "noise-chart-shaped"
        (target / "templates").mkdir(parents=True, exist_ok=False)
        shutil.copy2(self.chart_path / "Chart.yaml", target / "Chart.yaml")
        content = yaml.safe_dump_all(documents, sort_keys=False)
        # Script ConfigMaps can contain literal Go-template delimiters. Preserve
        # them byte-for-byte through the second Helm rendering pass.
        content = content.replace("{{", '{{ "{{" }}')
        (target / "templates" / "frozen.yaml").write_text(content)
        return HelmRelease(self.chart_name, target, self.namespace, self.release_name)


class NoiseGeneratorPlugin:
    def __init__(self, plugin_dir: Path, warnet_content: dict):
        self.namespace = warnet_content.get("namespace") or "default"
        self.release = HelmRelease.create(
            chart_name=CHART_NAME,
            chart_path=plugin_dir / "charts" / CHART_NAME,
            namespace=self.namespace,
        )
        self.seed = os.environ.get("BIP324_TRAFFIC_LAB_SEED")
        self.noise_profile = os.environ.get("BIP324_TRAFFIC_LAB_NOISE_PROFILE", "baseline")
        self.network_profile = os.environ.get("BIP324_TRAFFIC_LAB_NETWORK_PROFILE", "legacy")
        if self.noise_profile not in NOISE_PROFILES:
            raise ValueError(f"unknown noise profile: {self.noise_profile}")

    def deploy(self) -> None:
        release = self.release
        if self.network_profile == "shared-delay-v1":
            root = os.environ.get("BIP324_TRAFFIC_LAB_RUN_DIR")
            if not root:
                raise ValueError("shared network profile requires a run directory")
            release = release.shaped_chart(self.seed, self.noise_profile, root)
        elif self.network_profile != "legacy":
            raise ValueError(f"unknown network profile: {self.network_profile}")
        run_command(release.install_command(self.seed, self.noise_profile))
        print(f"[noise-generator] release: {self.release.release_name}")
        print(f"[noise-generator] namespace: {self.namespace}")
        if self.seed:
            print(f"[noise-generator] seed: {self.seed}")
        print(f"[noise-generator] profile: {self.noise_profile}")


@click.group()
@click.pass_context
def noise_generator(ctx):
    ctx.ensure_object(dict)
    ctx.obj[PLUGIN_DIR_TAG] = Path(__file__).resolve().parent


@noise_generator.command()
@click.argument("plugin_content", type=str)
@click.argument("warnet_content", type=str)
@click.pass_context
def entrypoint(ctx, plugin_content: str, warnet_content: str):
    json.loads(plugin_content)
    plugin = NoiseGeneratorPlugin(
        plugin_dir=ctx.obj[PLUGIN_DIR_TAG],
        warnet_content=json.loads(warnet_content),
    )
    plugin.deploy()


if __name__ == "__main__":
    noise_generator()
