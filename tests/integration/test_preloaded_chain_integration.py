"""Opt-in bounded preparation check, no PCAP or Kubernetes scenario.

Three Core processes share one disposable network-disabled container. Only its
loopback is used. No host datadir, Docker network or existing container is changed.
"""
import json
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import time
import unittest
import uuid

from bip324_traffic_lab.preloaded_chain import PreloadedChain, SteadyStateCoverage
from bip324_traffic_lab.node import BitcoinNode
from bip324_traffic_lab.config import BlockLoadProfile
from bip324_traffic_lab.process import CommandRunner


@unittest.skipUnless(os.environ.get("BIP324_TEST_BITCOIN_IMAGE"), "opt-in isolated Core preparation test")
class PreloadedChainIntegrationTest(unittest.TestCase):
    def test_local_preload_pruning_and_real_v2_full_block_response(self):
        image = os.environ["BIP324_TEST_BITCOIN_IMAGE"]
        container = "bip324-preload-test-" + uuid.uuid4().hex[:12]

        class DockerNode(BitcoinNode):
            def __init__(self, name, port):
                super().__init__(name, "isolated", CommandRunner())
                self._pod_ip, self._p2p_port = "127.0.0.1", port
                self.test_path = f"/tmp/{name}"

            def _command(self, arguments):
                return ["docker", "exec", "-i", container, "env",
                        f"PATH={self.test_path}/bin:/usr/local/bin:/usr/bin:/bin", *arguments]

            def exec(self, *arguments, check=True):
                return subprocess.run(self._command(arguments), check=check, text=True,
                                      capture_output=True, timeout=30).stdout.strip()

            def exec_input(self, *arguments, input_text):
                return subprocess.run(self._command(arguments), input=input_text, text=True,
                                      capture_output=True, check=True, timeout=90).stdout.strip()

        subprocess.run(["docker", "run", "-d", "--pull=never", "--network=none", "--name", container,
                        "--memory=2g", "--cpus=2", "--entrypoint", "sleep", image, "180"],
                       check=True, capture_output=True, timeout=20)
        try:
            nodes = [DockerNode(f"tank-{i:04d}", 18444 + (i - 1) * 1000) for i in range(1, 4)]
            for i, node in enumerate(nodes):
                config = (f"regtest=1\nserver=1\nlisten=1\ndnsseed=0\ndiscover=0\n"
                          f"v2transport=1\nfallbackfee=0.00001\ndbcache=32\nmaxmempool=20\n"
                          f"[regtest]\nconnect=0\nport={node._p2p_port}\nrpcport={18443 + i * 1000}\n")
                if i == 1:
                    config = "prune=1\nfastprune=1\n" + config
                wrapper = f'#!/bin/sh\nexec /usr/local/bin/bitcoin-cli -datadir={node.test_path} "$@"\n'
                node.exec("sh", "-c", f"mkdir -p {node.test_path}/bin; "
                          f"printf %s {shlex.quote(config)} > {node.test_path}/bitcoin.conf; "
                          f"printf %s {shlex.quote(wrapper)} > {node.test_path}/bin/bitcoin-cli; "
                          f"chmod +x {node.test_path}/bin/bitcoin-cli")
                try:
                    node.exec("bitcoind", f"-datadir={node.test_path}", "-daemonwait")
                except subprocess.CalledProcessError as error:
                    self.fail(error.stderr or error.stdout)
                node.create_wallet()
            with tempfile.TemporaryDirectory() as directory:
                chain = PreloadedChain(nodes, nodes[0], nodes[:2], 32,
                                        BlockLoadProfile(2, 64, 0.00001), "integration",
                                        Path(directory), late_blocks=True)
                started = time.monotonic()
                chain.prepare()
                print(f"[preload-test] chain ready in {time.monotonic()-started:.1f}s", flush=True)
                self.assertEqual(chain.metadata["height"], 800)
                self.assertEqual(nodes[2].block_count(), 0)
                self.assertEqual(nodes[1].block_count(), 800)
                self.assertFalse(json.loads(nodes[1].cli("getblockchaininfo"))["initialblockdownload"])
                self.assertGreater(nodes[1].balance(), 0)
                self.assertNotEqual(nodes[0].new_address(), nodes[1].new_address())
                coverage = SteadyStateCoverage(nodes[1], [nodes[0]], chain.history,
                                                "integration", Path(directory))
                coverage.prepare()
                nodes[1].add_peer(nodes[0])
                coverage.preflight()
                event = coverage.events[-1]
                self.assertEqual(event["action"], "received")
                self.assertGreater(event["block_message_bytes"], 0)
                self.assertEqual(nodes[1].block_count(), 800)
                self.assertGreaterEqual(len(coverage.history), 31)
                nodes[2].add_peer(nodes[0])
                deadline = time.monotonic() + 30
                while nodes[2].block_count() < 800 and time.monotonic() < deadline:
                    time.sleep(0.2)
                self.assertEqual(nodes[2].block_count(), 800)
                self.assertGreater(nodes[2].balance(), 0)
                print("[preload-test] warm node served/fetched real v2 block; cold node synced separately", flush=True)
        finally:
            subprocess.run(["docker", "rm", "-f", container], check=True,
                           capture_output=True, timeout=20)
