#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
IMAGE_NAME="${PIGMINT_DOCKER_IMAGE:-pigmint-mint22}"
CONTAINER_NAME="${PIGMINT_VNC_CONTAINER:-pigmint-mint-vnc}"

PORT=6080
BIND_ADDR="0.0.0.0"
VNC_PASSWORD=""
RESOLUTION="1280x800"
DETACH=0
STOP_ONLY=0
NO_GUI=0

usage() {
    cat <<EOF
Usage: $0 [options]

Launch an interactive Linux Mint 22.3 Cinnamon Docker desktop with noVNC so you can
try Pigmint from any browser on your LAN, Tailscale, or via SSH port-forwarding.

Options:
  --port <PORT>          Host port for noVNC HTTP UI (default: 6080)
  --localhost-only       Bind 127.0.0.1 only (use with SSH tunnel: ssh -L 6080:localhost:6080 ...)
  --password <SECRET>    Protect VNC login with a password (recommended on shared LANs)
  --resolution <WxH>     Virtual screen size (default: 1280x800, e.g. 1440x900)
  --no-auto-gui          Do not auto-open Pigmint Studio GUI on boot
  -d, --detach           Run container in background
  --stop                 Stop and remove running $CONTAINER_NAME container
  -h, --help             Show this help
EOF
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        --port)
            PORT="${2:?--port requires a value}"
            shift 2
            ;;
        --localhost-only)
            BIND_ADDR="127.0.0.1"
            shift
            ;;
        --password)
            VNC_PASSWORD="${2:?--password requires a value}"
            shift 2
            ;;
        --resolution)
            RESOLUTION="${2:?--resolution requires WxH}"
            shift 2
            ;;
        --no-auto-gui)
            NO_GUI=1
            shift
            ;;
        -d|--detach)
            DETACH=1
            shift
            ;;
        --stop)
            STOP_ONLY=1
            shift
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            echo "Unknown option: $1" >&2
            usage >&2
            exit 2
            ;;
    esac
done

if [[ "$STOP_ONLY" -eq 1 ]]; then
    docker rm -f "$CONTAINER_NAME" >/dev/null 2>&1 || true
    echo "Stopped $CONTAINER_NAME."
    exit 0
fi

echo "[1/2] Building Linux Mint 22.3 Cinnamon Docker image ($IMAGE_NAME)..."
docker build -t "$IMAGE_NAME" -f "$ROOT_DIR/docker/Dockerfile" "$ROOT_DIR"

# Replace any previous container of the same name
docker rm -f "$CONTAINER_NAME" >/dev/null 2>&1 || true

LAN_IP="$(ip -4 route get 1.1.1.1 2>/dev/null | awk '{for (i=1;i<=NF;i++) if ($i=="src") {print $(i+1); exit}}' || true)"
TS_IP="$(ip -4 addr show tailscale0 2>/dev/null | awk '/inet / {split($2,a,"/"); print a[1]; exit}' || true)"

DOCKER_ARGS=(
    --rm
    --name "$CONTAINER_NAME"
    --shm-size=1g
    -p "${BIND_ADDR}:${PORT}:6080"
    -v "${ROOT_DIR}:/workspace"
    -e "VNC_RESOLUTION=${RESOLUTION}"
    -e "PIGMINT_AUTO_LAUNCH_GUI=$((1 - NO_GUI))"
)

if [[ -n "$VNC_PASSWORD" ]]; then
    DOCKER_ARGS+=(-e "VNC_PASSWORD=${VNC_PASSWORD}")
fi

echo
echo "[2/2] Starting Linux Mint 22.3 Cinnamon desktop ($CONTAINER_NAME)..."
echo "========================================================================"
if [[ "$BIND_ADDR" == "0.0.0.0" ]]; then
    if [[ -n "$LAN_IP" ]]; then
        echo "  LAN browser URL      : http://${LAN_IP}:${PORT}/vnc.html?autoconnect=true&resize=scale"
    fi
    if [[ -n "$TS_IP" ]]; then
        echo "  Tailscale URL        : http://${TS_IP}:${PORT}/vnc.html?autoconnect=true&resize=scale"
    fi
fi
echo "  SSH tunnel fallback  : ssh -L ${PORT}:localhost:${PORT} ${USER}@${LAN_IP:-<this-host>}"
echo "    then open locally  : http://localhost:${PORT}/vnc.html?autoconnect=true&resize=scale"
echo "  Stop container       : $0 --stop"
echo "========================================================================"
echo

if [[ "$DETACH" -eq 1 ]]; then
    docker run -d "${DOCKER_ARGS[@]}" "$IMAGE_NAME" --vnc >/dev/null
    echo "Container '$CONTAINER_NAME' is running in background."
    echo "View logs with: docker logs -f $CONTAINER_NAME"
else
    exec docker run "${DOCKER_ARGS[@]}" "$IMAGE_NAME" --vnc
fi
