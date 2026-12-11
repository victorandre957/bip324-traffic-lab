"""Real HTTP transfers over the isolated Tor network, with observable success."""
import http.client
import os
import random
import socket
import time
from noise_metrics import emit


def recv_exact(sock, size):
    parts = bytearray()
    while len(parts) < size:
        chunk = sock.recv(size - len(parts))
        if not chunk:
            raise ConnectionError("truncated SOCKS reply")
        parts.extend(chunk)
    return bytes(parts)


def socks_connect(sock, target_ip, target_port):
    sock.sendall(b"\x05\x01\x00")
    if recv_exact(sock, 2) != b"\x05\x00":
        raise ConnectionError("SOCKS authentication negotiation failed")
    sock.sendall(b"\x05\x01\x00\x01" + socket.inet_aton(target_ip) + target_port.to_bytes(2, "big"))
    reply = recv_exact(sock, 4)
    if reply[:3] != b"\x05\x00\x00":
        raise ConnectionError(f"SOCKS connect failed: {reply.hex()}")
    if reply[3] == 1:
        recv_exact(sock, 4)
    elif reply[3] == 4:
        recv_exact(sock, 16)
    elif reply[3] == 3:
        recv_exact(sock, recv_exact(sock, 1)[0])
    else:
        raise ConnectionError("invalid SOCKS address type")
    recv_exact(sock, 2)


class TorSocksClient:
    def __init__(self):
        self.rng = random.Random(os.environ["SEED"])

    def fetch_once(self):
        host, port = os.environ["TARGET_HOST"], int(os.environ["TARGET_PORT"])
        with socket.create_connection(("127.0.0.1", 9050), timeout=20) as sock:
            sock.settimeout(30)
            socks_connect(sock, socket.gethostbyname(host), port)
            size = self.rng.randint(1024, 131072)
            sock.sendall((f"GET /?bytes={size} HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n").encode())
            response = http.client.HTTPResponse(sock)
            response.begin()
            received = len(response.read())
            if response.status != 200 or received != size:
                raise RuntimeError(f"incomplete HTTP transfer: status={response.status} bytes={received}")
            emit("tor", received=received)

    def run_forever(self):
        while True:
            try:
                self.fetch_once()
            except (OSError, http.client.HTTPException, RuntimeError) as error:
                emit("tor", error=error)
                time.sleep(3)
            time.sleep(self.rng.uniform(float(os.environ["MIN_SLEEP_MS"]),
                                       float(os.environ["MAX_SLEEP_MS"])) / 1000)


if __name__ == "__main__":
    TorSocksClient().run_forever()
