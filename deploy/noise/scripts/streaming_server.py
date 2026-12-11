import os
import random
import socket
import time


class StreamingServer:
    session_timeout_seconds = 10.0

    def __init__(self, port, min_bytes, max_bytes, interval_ms, seed):
        if interval_ms <= 0:
            raise ValueError("INTERVAL_MS must be positive")
        self.min_bytes = min_bytes
        self.max_bytes = max_bytes
        self.interval_seconds = interval_ms / 1000.0
        self.rng = random.Random(seed)
        self.socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.socket.bind(("0.0.0.0", port))

    def run_forever(self):
        print(f"[streaming-server] listening on {self.socket.getsockname()[1]}", flush=True)
        client = None
        expires_at = next_send = 0.0
        while True:
            now = time.monotonic()
            if client is not None and now >= expires_at:
                client = None
            if client is not None and now >= next_send:
                size = self.rng.randint(self.min_bytes, self.max_bytes)
                self.socket.sendto(self.rng.randbytes(size), client)
                # If the loop ran late, start a fresh interval rather than send a burst.
                next_send = time.monotonic() + self.interval_seconds
                continue

            # Receive a heartbeat only until the next send or session expiry is due.
            timeout = None if client is None else min(next_send, expires_at) - now
            self.socket.settimeout(timeout)
            try:
                message, address = self.socket.recvfrom(1024)
            except socket.timeout:
                continue
            if message != b"hello":
                continue
            now = time.monotonic()
            if address != client:
                client = address
                next_send = now
            expires_at = now + self.session_timeout_seconds


if __name__ == "__main__":
    StreamingServer(
        int(os.environ["PORT"]),
        int(os.environ["MIN_BYTES"]),
        int(os.environ["MAX_BYTES"]),
        int(os.environ["INTERVAL_MS"]),
        os.environ["SEED"],
    ).run_forever()
