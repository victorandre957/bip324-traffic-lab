"""Application-level evidence; never used as passive detector input."""
import json
import time


_pending = {}
_last = {}

def emit(protocol, *, received=0, sent=0, error=None):
    now = time.time()
    if error is None:
        previous = _pending.setdefault(protocol, [0, 0])
        previous[0] += received
        previous[1] += sent
        if now - _last.get(protocol, 0) < 2:
            return
        received, sent = previous
        _pending[protocol] = [0, 0]
        _last[protocol] = now
    print("NOISE_METRIC " + json.dumps({
        "timestamp": time.time(), "protocol": protocol,
        "ok": error is None, "received_bytes": received, "sent_bytes": sent,
        "error": str(error)[:200] if error is not None else None,
    }, sort_keys=True), flush=True)
