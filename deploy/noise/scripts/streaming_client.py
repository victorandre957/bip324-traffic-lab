import os
import random
import socket
import time
from noise_metrics import emit


SERVER = os.environ["SERVER"]
PORT = int(os.environ["PORT"])
HELLO_EVERY = int(os.environ["HELLO_EVERY"])
SESSION_MIN_SEC = float(os.environ["SESSION_MIN_SEC"])
SESSION_MAX_SEC = float(os.environ["SESSION_MAX_SEC"])
PAUSE_MIN_SEC = float(os.environ["PAUSE_MIN_SEC"])
PAUSE_MAX_SEC = float(os.environ["PAUSE_MAX_SEC"])
SEED = os.environ["SEED"]


class StreamingClient:
    def __init__(self, server, port, hello_interval, seed):
        self.server = server
        self.port = port
        self.hello_interval = hello_interval
        self.rng = random.Random(seed)

    def run_forever(self):
        print(f"[streaming-client] target {self.server}:{self.port}", flush=True)
        while True:
            try:
                self.run_session()
            except OSError as exception:
                # The client pod may start before the Kubernetes Service is in DNS.
                emit("udp-streaming", error=exception)
                time.sleep(2)
            else:
                pause = self.rng.uniform(PAUSE_MIN_SEC, PAUSE_MAX_SEC)
                print(f"[streaming-client] session closed; pause={pause:.2f}s", flush=True)
                time.sleep(pause)

    def run_session(self):
        duration = self.rng.uniform(SESSION_MIN_SEC, SESSION_MAX_SEC)
        deadline = time.time() + duration
        print(f"[streaming-client] session opened; duration={duration:.2f}s", flush=True)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client_socket:
            client_socket.bind(("0.0.0.0", 0))
            client_socket.settimeout(2.0)
            last_hello = 0.0
            while time.time() < deadline:
                now = time.time()
                if now - last_hello >= self.hello_interval:
                    client_socket.sendto(b"hello", (self.server, self.port))
                    last_hello = now
                self.receive_stream(client_socket)

    @staticmethod
    def receive_stream(client_socket):
        try:
            payload, _ = client_socket.recvfrom(2048)
            emit("udp-streaming", received=len(payload))
        except socket.timeout:
            return


StreamingClient(SERVER, PORT, HELLO_EVERY, SEED).run_forever()
