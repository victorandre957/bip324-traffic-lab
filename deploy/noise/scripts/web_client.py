"""Local HTTP workloads with both short and persistent connections.

Synthetic workload scenarios, not a calibrated Internet traffic distribution.
"""
import http.client
import os
import random
import ssl
import time
from noise_metrics import emit


class WebClient:
    def __init__(self, tls=False):
        self.protocol = "https" if tls else "http"
        self.server, self.port = os.environ["SERVER"], int(os.environ["PORT"])
        self.rng = random.Random(os.environ["SEED"])
        self.minimum = float(os.environ["MIN_SLEEP"])
        self.maximum = float(os.environ["MAX_SLEEP"])
        self.context = None
        if tls:
            self.context = ssl.create_default_context(cafile="/tls/tls.crt")
            self.context.check_hostname = False
            self.context.minimum_version = ssl.TLSVersion.TLSv1_2
        # Each client has a different activity rate; sessions also vary within a client.
        self.activity = self.rng.uniform(0.3, 3.0)

    def connection(self):
        kwargs = {"timeout": 20}
        if self.context:
            return http.client.HTTPSConnection(self.server, self.port, context=self.context, **kwargs)
        return http.client.HTTPConnection(self.server, self.port, **kwargs)

    def run_session(self):
        mode = self.rng.choices(["browse", "bulk", "interactive"], [0.5, 0.2, 0.3])[0]
        persistent = self.rng.random() < 0.7
        duration = self.rng.choice([self.rng.uniform(2, 30), self.rng.uniform(60, 7200)])
        deadline = time.monotonic() + duration
        connection = self.connection()
        try:
            while True:
                maximum = 4 * 1024 * 1024 if mode == "bulk" else 256 * 1024
                size = max(64, min(maximum, int(self.rng.lognormvariate(9.5, 1.6))))
                upload = self.rng.random() < (0.4 if mode == "interactive" else 0.15)
                body = self.rng.randbytes(size) if upload else None
                connection.request("POST" if upload else "GET", f"/?bytes={size}", body=body)
                response = connection.getresponse()
                received = len(response.read())
                if response.status not in (200, 204):
                    raise RuntimeError(f"HTTP status {response.status}")
                if not upload and received != size:
                    raise RuntimeError(f"incomplete response: {received}/{size}")
                emit(self.protocol, received=received, sent=len(body or b""))
                if not persistent or time.monotonic() >= deadline:
                    return
                time.sleep(self.activity * self.rng.uniform(self.minimum, self.maximum))
        finally:
            connection.close()

    def run_forever(self):
        time.sleep(self.rng.uniform(0, 5))
        while True:
            try:
                self.run_session()
            except (OSError, http.client.HTTPException, RuntimeError) as error:
                emit(self.protocol, error=error)
            time.sleep(self.rng.uniform(self.minimum, self.maximum) * self.activity)
