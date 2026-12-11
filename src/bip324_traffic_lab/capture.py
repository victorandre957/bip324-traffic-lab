"""Helm deployment and readiness of the bridge sniffer."""

from __future__ import annotations
import time
from pathlib import Path
from .config import SimulationPaths
from .process import CommandRunner


class SnifferDeployment:
    release_name = "isp-sniffer-capture"

    def __init__(self, namespace: str, paths: SimulationPaths, commands: CommandRunner):
        self.namespace = namespace
        self.paths = paths
        self.commands = commands
        self.chart_path = paths.simulation_root / "deploy/capture"
        self.selector = f"app=isp-sniffer,capture-release={self.release_name}"
        self.installed = False
        self.pod_name = ""
        self.node_name = ""
        self.pod_ips = []

    def deploy(self) -> str:
        self.installed = True
        self.commands.run(
            "helm",
            "upgrade",
            "--install",
            self.release_name,
            self.chart_path,
            "--namespace",
            self.namespace,
            "--create-namespace",
            "--set",
            f"namespace={self.namespace}",
            "--set-string",
            f"sniffer.nodeName={self.node_name}",
            "--set-string",
            "sniffer.podIPs=" + " ".join(self.pod_ips),
        )
        self.installed = True
        sniffer_pod = self._wait_for_pod_name()
        self.pod_name = sniffer_pod
        self._wait_until_ready()
        self._wait_until_capturing(sniffer_pod)
        return sniffer_pod

    def uninstall(self) -> None:
        self.commands.run(
            "helm",
            "uninstall",
            self.release_name,
            "--namespace",
            self.namespace,
            check=False,
        )
        # A standalone Pod can remain Terminating after Helm reports success.
        # Waiting here prevents a subsequent run from trying to patch that old Pod.
        self.commands.run(
            "kubectl",
            "-n",
            self.namespace,
            "wait",
            "pod",
            "-l",
            self.selector,
            "--for=delete",
            "--timeout=60s",
            check=False,
        )

    def write_diagnostics(self, destination: Path) -> None:
        pod_name = self.pod_name or self._wait_for_existing_pod_name()
        commands = [
            (
                "pod description",
                "kubectl",
                "-n",
                self.namespace,
                "describe",
                "pod",
                pod_name,
            ),
            ("container logs", "kubectl", "-n", self.namespace, "logs", pod_name),
            (
                "previous container logs",
                "kubectl",
                "-n",
                self.namespace,
                "logs",
                pod_name,
                "--previous",
            ),
        ]
        sections = []
        for title, *command in commands:
            sections.append(f"===== {title} =====\n")
            sections.append(self.commands.combined_output(*command))
            sections.append("\n")
        destination.write_text("".join(sections), encoding="utf-8")

    def _wait_for_existing_pod_name(self) -> str:
        return self.commands.output(
            "kubectl",
            "-n",
            self.namespace,
            "get",
            "pods",
            "-l",
            self.selector,
            "-o",
            "jsonpath={.items[0].metadata.name}",
            check=False,
        )

    def _wait_for_pod_name(self) -> str:
        for _ in range(60):
            pod_name = self.commands.output(
                "kubectl",
                "-n",
                self.namespace,
                "get",
                "pods",
                "-l",
                self.selector,
                "-o",
                "jsonpath={.items[0].metadata.name}",
                check=False,
            )
            if pod_name:
                return pod_name
            time.sleep(1)
        raise RuntimeError("isp-sniffer pod not found")

    def _wait_until_ready(self) -> None:
        self.commands.run(
            "kubectl",
            "-n",
            self.namespace,
            "wait",
            "pod",
            "-l",
            self.selector,
            "--for=condition=Ready",
            "--timeout=120s",
        )

    def _wait_until_capturing(self, pod_name: str) -> None:
        for _ in range(30):
            logs = self.commands.output(
                "kubectl",
                "-n",
                self.namespace,
                "logs",
                pod_name,
                check=False,
            )
            if "[isp-sniffer] capture-ready" in logs:
                return
            time.sleep(1)
        raise RuntimeError("isp-sniffer did not start packet capture")
