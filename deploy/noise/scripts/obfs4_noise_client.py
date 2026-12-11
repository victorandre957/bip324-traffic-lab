import os
import random
import socket
import time
from noise_metrics import emit


SERVER = os.environ["SERVER"]
PORT = int(os.environ["PORT"])
MIN_SLEEP_MS = int(os.environ["MIN_SLEEP_MS"])
MAX_SLEEP_MS = int(os.environ["MAX_SLEEP_MS"])
MIN_BYTES = int(os.environ["MIN_BYTES"])
MAX_BYTES = int(os.environ["MAX_BYTES"])
SESSION_MIN_SEC = float(os.environ["SESSION_MIN_SEC"])
SESSION_MAX_SEC = float(os.environ["SESSION_MAX_SEC"])
PAUSE_MIN_SEC = float(os.environ["PAUSE_MIN_SEC"])
PAUSE_MAX_SEC = float(os.environ["PAUSE_MAX_SEC"])
SEED = os.environ["SEED"]


class Obfs4NoiseClient:
    def __init__(self):
        self.rng = random.Random(SEED)

    def run_forever(self):
        print(f"[obfs4-noise-client] target {SERVER}:{PORT}", flush=True)
        while True:
            try:
                self.run_session()
            except OSError as exception:
                emit("obfs4-shaped", error=exception)
                time.sleep(2)
            else:
                pause = self.rng.uniform(PAUSE_MIN_SEC, PAUSE_MAX_SEC)
                print(f"[obfs4-noise-client] session closed; pause={pause:.2f}s", flush=True)
                time.sleep(pause)

    def run_session(self):
        duration = self.rng.uniform(SESSION_MIN_SEC, SESSION_MAX_SEC)
        deadline = time.time() + duration
        print(f"[obfs4-noise-client] session opened; duration={duration:.2f}s", flush=True)
        with socket.create_connection((SERVER, PORT), timeout=5) as conn:
            conn.settimeout(2.0)
            conn.sendall(self.random_payload(64, 1536))
            try:
                conn.recv(4096)
            except socket.timeout:
                pass
            while time.time() < deadline:
                conn.sendall(self.random_payload(MIN_BYTES, MAX_BYTES))
                try:
                    received = conn.recv(4096)
                    if not received:
                        raise ConnectionError("peer closed")
                    emit("obfs4-shaped", received=len(received))
                except socket.timeout:
                    pass
                sleep_ms = self.rng.randint(MIN_SLEEP_MS, MAX_SLEEP_MS)
                time.sleep(sleep_ms / 1000.0)

    def random_payload(self, min_bytes, max_bytes):
        size = self.rng.randint(min_bytes, max_bytes)
        return bytes(self.rng.getrandbits(8) for _ in range(size))


Obfs4NoiseClient().run_forever()
