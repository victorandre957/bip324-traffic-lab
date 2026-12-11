"""Subprocess boundary for local commands and Kubernetes RPC."""

from __future__ import annotations
import os
import subprocess
from pathlib import Path


class CommandRunner:
    def input_output(self, *command, input_text):
        result = subprocess.run(
            [str(part) for part in command],
            input=input_text,
            text=True,
            capture_output=True,
            check=True,
            timeout=600,
        )
        return result.stdout.strip()

    def run(
        self,
        *command: str | Path,
        check: bool = True,
        env: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess:
        command_env = os.environ.copy()
        if env:
            command_env.update(env)
        return subprocess.run([str(part) for part in command], check=check, env=command_env)

    def output(self, *command: str | Path, check: bool = True) -> str:
        result = subprocess.run(
            [str(part) for part in command],
            check=check,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        return result.stdout.strip()

    def combined_output(self, *command: str | Path) -> str:
        result = subprocess.run(
            [str(part) for part in command],
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        return result.stdout
