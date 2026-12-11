import http.client
import importlib.util
import os
from pathlib import Path
import select
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "deploy/noise/scripts"
sys.path.insert(0, str(SCRIPTS))
from tor_socks_client import recv_exact, socks_connect


class FragmentedSocket:
    def __init__(self, response):
        self.response = bytearray(response)
        self.sent = []

    def recv(self, size):
        value = bytes(self.response[:1])
        del self.response[:1]
        return value

    def sendall(self, data):
        self.sent.append(data)


class NoiseClientTest(unittest.TestCase):
    def test_socks_negotiation_handles_fragmented_replies(self):
        sock = FragmentedSocket(b"\x05\x00\x05\x00\x00\x01\x7f\x00\x00\x01\x00\x50")
        socks_connect(sock, "10.0.0.2", 8080)
        self.assertEqual(sock.sent[1][-2:], (8080).to_bytes(2, "big"))
        self.assertFalse(sock.response)

    def test_socks_rejects_truncated_or_failed_responses(self):
        with self.assertRaises(ConnectionError):
            recv_exact(FragmentedSocket(b"a"), 2)
        with self.assertRaisesRegex(ConnectionError, "connect failed"):
            socks_connect(FragmentedSocket(b"\x05\x00\x05\x01\x00\x01"), "10.0.0.2", 80)

    def test_http_persistent_connection_and_variable_transfers(self):
        self.check_server(tls=False)

    def test_udp_streaming_keeps_sending_after_one_hello(self):
        env = {**os.environ, "PORT": "0", "MIN_BYTES": "200", "MAX_BYTES": "1400",
               "INTERVAL_MS": "40", "SEED": "streaming-test"}
        with subprocess.Popen(
            [sys.executable, str(SCRIPTS / "streaming_server.py")],
            env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        ) as server:
            try:
                self.assertTrue(select.select([server.stdout], [], [], 5)[0])
                ready = server.stdout.readline()
                self.assertIn("listening on", ready, ready)
                address = ("127.0.0.1", int(ready.rsplit(None, 1)[-1]))
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client:
                    client.sendto(b"hello", address)
                    deadline = time.monotonic() + 0.8
                    packets = []
                    for _ in range(8):
                        remaining = deadline - time.monotonic()
                        self.assertGreater(remaining, 0, "stream stalled after its first datagram")
                        client.settimeout(remaining)
                        payload, sender = client.recvfrom(2048)
                        self.assertEqual(sender, address)
                        self.assertTrue(200 <= len(payload) <= 1400)
                        packets.append((time.monotonic(), len(payload)))
                    self.assertGreater(packets[-1][0] - packets[0][0], 0.15)
                    self.assertGreater(len({size for _, size in packets}), 1)
            finally:
                server.terminate()
                server.wait(timeout=5)

    @unittest.skipUnless(shutil.which("openssl"), "openssl is needed for a temporary test certificate")
    def test_https_real_tls_persistent_connection(self):
        self.check_server(tls=True)

    def check_server(self, tls):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with socket.socket() as listener:
                listener.bind(("127.0.0.1", 0))
                port = listener.getsockname()[1]
            env = {**os.environ, "PORT": str(port), "MIN_BYTES": "100", "MAX_BYTES": "200",
                   "SEED": "test", "BIND_HOST": "127.0.0.1"}
            if tls:
                cert, key = root / "cert.pem", root / "key.pem"
                subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                                "-keyout", str(key), "-out", str(cert), "-days", "1", "-subj", "/CN=localhost"],
                               check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                env.update(TLS_CERT=str(cert), TLS_KEY=str(key))
            with (root / "server.log").open("w+") as log:
                server = subprocess.Popen([sys.executable, "-u", str(SCRIPTS / ("https_server.py" if tls else "http_server.py"))],
                                          env=env, stdout=log, stderr=log)
                try:
                    for _ in range(100):
                        try:
                            with socket.create_connection(("127.0.0.1", port), timeout=0.1):
                                break
                        except OSError:
                            if server.poll() is not None:
                                log.seek(0)
                                self.fail(log.read())
                            time.sleep(0.02)
                    if tls:
                        context = ssl.create_default_context(cafile=str(cert))
                        context.check_hostname = False
                        conn = http.client.HTTPSConnection("127.0.0.1", port, timeout=3, context=context)
                    else:
                        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
                    try:
                        conn.request("GET", "/?bytes=12345")
                        self.assertEqual(len(conn.getresponse().read()), 12345)
                        original_socket = conn.sock
                        conn.request("POST", "/", body=b"payload")
                        response = conn.getresponse()
                        self.assertEqual(response.status, 204)
                        response.read()
                        conn.request("GET", "/?bytes=731")
                        self.assertEqual(len(conn.getresponse().read()), 731)
                        self.assertIs(conn.sock, original_socket)
                    finally:
                        conn.close()
                finally:
                    server.terminate()
                    server.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()
