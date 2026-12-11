import http.server
import os
import random
from urllib.parse import urlparse, parse_qs
import ssl


MIN_BYTES = int(os.environ["MIN_BYTES"])
MAX_BYTES = int(os.environ["MAX_BYTES"])
PORT = int(os.environ["PORT"])
SEED = os.environ["SEED"]


class Payload:
    def __init__(self, min_bytes, max_bytes, seed):
        self.min_bytes = min_bytes
        self.max_bytes = max_bytes
        self.rng = random.Random(seed)

    def build(self):
        size = self.rng.randint(self.min_bytes, self.max_bytes)
        return bytes(self.rng.getrandbits(8) for _ in range(size))


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    payload = Payload(MIN_BYTES, MAX_BYTES, SEED)

    def do_GET(self):
        query = parse_qs(urlparse(self.path).query)
        try:
            size = min(4 * 1024 * 1024, max(1, int(query.get("bytes", ["0"])[0])))
        except ValueError:
            self.send_error(400)
            return
        body = self.payload.rng.randbytes(size) if "bytes" in query else self.payload.build()
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        self.rfile.read(length)
        self.send_response(204)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, fmt, *args):
        return


context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
context.minimum_version = ssl.TLSVersion.TLSv1_2
context.maximum_version = ssl.TLSVersion.TLSv1_3
context.load_cert_chain(os.environ.get("TLS_CERT", "/tls/tls.crt"), os.environ.get("TLS_KEY", "/tls/tls.key"))
server = http.server.ThreadingHTTPServer((os.environ.get("BIND_HOST", "0.0.0.0"), PORT), Handler)
server.socket = context.wrap_socket(server.socket, server_side=True)
print(f"[https-server] listening on {PORT} with TLS 1.3", flush=True)
server.serve_forever()
