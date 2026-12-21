#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
IMAGE_NAME="${PIGMINT_DOCKER_IMAGE:-pigmint-mint22}"
SCREENSHOT_DIR="$ROOT_DIR/docker/screenshots"

mkdir -p "$SCREENSHOT_DIR"

echo "[1/3] Building Linux Mint 22.3 Cinnamon Docker image ($IMAGE_NAME)..."
docker build -t "$IMAGE_NAME" -f "$ROOT_DIR/docker/Dockerfile" "$ROOT_DIR"

echo "[2/3] Running Pigmint E2E test suite inside Linux Mint 22.3 Cinnamon..."
docker run --rm \
    --shm-size=1g \
    -v "$ROOT_DIR:/workspace" \
    -e PIGMINT_DOCKER_E2E=1 \
    -e PIGMINT_SCREENSHOT_DIR=/workspace/docker/screenshots \
    "$IMAGE_NAME" \
    --exec pytest -v -s -o cache_dir=/tmp/pytest_cache tests/test_mint_e2e.py

echo "[3/3] E2E complete. Screenshots saved in $SCREENSHOT_DIR"
ls -lh "$SCREENSHOT_DIR" || true
