"""Role-independent, seeded egress delay profiles shared by every application pod."""

import hashlib
import random

PROFILES = ("legacy", "shared-delay-v1")
IMAGE = "nicolaka/netshoot:latest"


def conditions(seed, pod_name):
    if not seed:
        raise ValueError("shared-delay-v1 requires an explicit saved experiment seed")
    digest = hashlib.sha256(f"{seed}:shared-delay-v1:{pod_name}".encode()).digest()
    rng = random.Random(int.from_bytes(digest, "big"))
    delay = rng.randint(5, 150)
    jitter = max(1, round(delay * rng.uniform(0.10, 0.25)))
    return {
        "delay_ms": delay,
        "jitter_ms": jitter,
        "loss_percent": 0.0,
        "jitter_correlation_percent": 25,
        "preserve_packet_order": True,
        "queue_limit_packets": 10000,
    }


def container(seed, pod_name, persistent=False):
    setting = conditions(seed, pod_name)
    delay, jitter = setting["delay_ms"], setting["jitter_ms"]
    command = (
        f"set -eu; tc qdisc replace dev eth0 root handle 1: netem limit 10000 delay {delay}ms {jitter}ms 25%; "
        "tc qdisc replace dev eth0 parent 1:1 handle 10: pfifo limit 10000; "
        f"echo '[netem] applied profile=shared-delay-v1 delay={delay}ms jitter={jitter}ms'; "
        "tc qdisc show dev eth0"
    )
    if persistent:
        command += "; sleep infinity"
    return {
        "name": "latency-shaper",
        "image": IMAGE,
        "imagePullPolicy": "IfNotPresent",
        "securityContext": {"runAsUser": 0, "capabilities": {"add": ["NET_ADMIN"]}},
        "command": ["/bin/sh", "-c"],
        "args": [command],
        "resources": {
            "requests": {"cpu": "5m", "memory": "16Mi"},
            "limits": {"cpu": "100m", "memory": "64Mi"},
        },
    }


def shape_noise_documents(documents, seed):
    """Prepend netem to rendered pods before any server-wait init container."""
    pods = 0
    for doc in documents:
        if not doc or doc.get("kind") != "Pod":
            continue
        if doc.get("metadata", {}).get("labels", {}).get("app") != "noise-generator":
            raise ValueError("unexpected Pod in noise chart; refusing partial shaping")
        spec = doc["spec"]
        initial = spec.setdefault("initContainers", [])
        if any(c["name"] == "latency-shaper" for c in initial + spec.get("containers", [])):
            raise ValueError("duplicate latency-shaper")
        initial.insert(0, container(seed, doc["metadata"]["name"]))
        pods += 1
    if not pods:
        raise ValueError("noise rendering produced no pods")
    return documents


def shape_bitcoin_network(document, seed):
    for node in document["nodes"]:
        extra = node.setdefault("extraContainers", [])
        extra[:] = [c for c in extra if c["name"] != "latency-shaper"]
        extra.append(container(seed, node["name"], persistent=True))
    return document
