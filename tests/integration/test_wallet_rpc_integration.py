"""Opt-in short wallet regression against the actual lab image; no captures.

Run from the lab with BIP324_TEST_BITCOIN_IMAGE set. Uses one disposable
network-disabled Docker container and never touches existing containers/data.
"""

import json
import os
import random
import subprocess
import time
import unittest
import uuid

from bip324_traffic_lab.node import BitcoinNode
from bip324_traffic_lab.process import CommandRunner


@unittest.skipUnless(os.environ.get("BIP324_TEST_BITCOIN_IMAGE"), "opt-in Docker wallet test")
class WalletRPCIntegrationTest(unittest.TestCase):
    def test_compactsize_boundary_and_independent_confirmed_inputs(self):
        image = os.environ["BIP324_TEST_BITCOIN_IMAGE"]
        container = "bip324-wallet-test-" + uuid.uuid4().hex[:12]

        class DockerNode(BitcoinNode):
            def exec(self, *arguments, check=True):
                if arguments[0] == "bitcoin-cli":
                    arguments = (arguments[0], "-datadir=/tmp/lab-wallet", "-regtest", *arguments[1:])
                return subprocess.run(
                    ["docker", "exec", container, *arguments],
                    capture_output=True, text=True, check=check, timeout=20,
                ).stdout.strip()

        subprocess.run([
            "docker", "run", "-d", "--pull=never", "--network=none", "--name", container,
            "--memory=1g", "--entrypoint", "sh", image, "-c",
            "mkdir -p /tmp/lab-wallet; exec bitcoind -datadir=/tmp/lab-wallet "
            "-regtest -server=1 -listen=0 -connect=0 -dnsseed=0 -discover=0 "
            "-nosettings -dbcache=64 -maxmempool=50 -fallbackfee=0.00001",
        ], check=True, capture_output=True, text=True, timeout=20)
        try:
            node = DockerNode("tank-0001", "isolated-wallet-test", CommandRunner())
            # new_addresses runs bitcoin-cli inside a shell. Point its default
            # datadir at the same temporary directory without host networking.
            node.exec("sh", "-c", "mkdir -p /root/.bitcoin; printf 'datadir=/tmp/lab-wallet\nregtest=1\n' > /root/.bitcoin/bitcoin.conf")
            for _ in range(100):
                try:
                    node.cli("getblockchaininfo")
                    break
                except subprocess.CalledProcessError:
                    time.sleep(0.1)
            else:
                self.fail("isolated wallet RPC did not become ready")
            node.create_wallet()
            node.generate_blocks(120)
            node.send_many({address: 0.05 for address in node.new_addresses(256)})
            node.generate_blocks(1)
            recipients = node.new_addresses(512)
            outputs = {address: 0.00001 for address in recipients[:252]}
            # Reproduce the baseline bug through the original RPC path first.
            with self.assertRaises(subprocess.CalledProcessError) as caught:
                node.wallet_cli("-named", "send", "outputs=" + json.dumps(outputs),
                                'options={"minconf":1,"add_to_wallet":true}')
            self.assertEqual(caught.exception.returncode, 4)
            self.assertIn("Fee needed > fee paid", caught.exception.stderr)
            print("[wallet-test] reproduced fee shortfall at 252 recipients", flush=True)

            # Include both sides of the CompactSize boundary and a varied load.
            rng = random.Random(42)
            counts = [128, 251, 252, 253, 254, 255, 256, 511, 512]
            counts += [rng.randint(128, 512) for _ in range(24)]
            for count in counts:
                txid = node.send_many({address: 0.00001 for address in recipients[:count]})
                if count == 252:
                    decoded = json.loads(node.cli("getrawtransaction", txid, "true"))
                    delivered = {
                        output["scriptPubKey"].get("address"): output["value"]
                        for output in decoded["vout"]
                    }
                    self.assertTrue(set(recipients[:count]).issubset(delivered))
                    self.assertEqual(len(decoded["vout"]), 253)  # recipients plus change
                    self.assertTrue(all(0 < delivered[address] < 0.00001 for address in recipients[:count]))
            mempool = json.loads(node.cli("getrawmempool", "true"))
            self.assertEqual(len(mempool), len(counts))
            self.assertTrue(all(not entry["depends"] for entry in mempool.values()))
            self.assertEqual(node.block_count(), 121)
            self.assertGreaterEqual(node.fee_shortfall_recoveries, 1)
            print(f"[wallet-test] {len(counts)} payments accepted without additional blocks", flush=True)
        finally:
            subprocess.run(["docker", "rm", "-f", container],
                           check=True, capture_output=True, timeout=20)


if __name__ == "__main__":
    unittest.main()
