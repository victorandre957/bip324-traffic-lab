#!/usr/bin/env bash
set -euo pipefail

LAB_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
IMAGE_TAG="${1:-bip324-traffic-lab-torrent:2.0.11}"

docker build -t "$IMAGE_TAG" "$LAB_DIR/docker/noise-torrent"
