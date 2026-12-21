#!/usr/bin/env bash
set -euo pipefail

if [[ "${EUID}" -eq 0 ]]; then
    echo "Error: Do not run install.sh with sudo/root. Run as your normal desktop user." >&2
    echo "       Pass --with-browser-policy if you want to install the optional sudoers helper." >&2
    exit 1
fi

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if ! python3 -m pip --version >/dev/null 2>&1; then
    echo "Error: python3-pip is not installed." >&2
    echo "Install prerequisites on Linux Mint with:" >&2
    echo "  sudo apt update && sudo apt install -y python3-pip python3-pil python3-gi gir1.2-gtk-3.0" >&2
    exit 1
fi

echo "Installing Pigmint for current user (${USER})..."
python3 -m pip install --user --break-system-packages -e "$ROOT_DIR"

PIGMINT_BIN="$HOME/.local/bin/pigmint"
PIGMINT_GUI_BIN="$HOME/.local/bin/pigmint-gui"
if [[ ! -x "$PIGMINT_BIN" ]] && command -v pigmint >/dev/null 2>&1; then
    PIGMINT_BIN="$(command -v pigmint)"
fi
if [[ ! -x "$PIGMINT_GUI_BIN" ]] && command -v pigmint-gui >/dev/null 2>&1; then
    PIGMINT_GUI_BIN="$(command -v pigmint-gui)"
fi

mkdir -p "$HOME/.local/share/applications" "$HOME/.config/autostart" "$HOME/.config/systemd/user"

sed "s|^Exec=pigmint-gui$|Exec=${PIGMINT_GUI_BIN}|" \
    "$ROOT_DIR/data/pigmint.desktop" \
    > "$HOME/.local/share/applications/pigmint.desktop"

sed "s|^Exec=pigmint watch$|Exec=${PIGMINT_BIN} watch|" \
    "$ROOT_DIR/data/pigmint-watcher.desktop" \
    > "$HOME/.config/autostart/pigmint-watcher.desktop"

sed "s|^ExecStart=.*$|ExecStart=${PIGMINT_BIN} watch|" \
    "$ROOT_DIR/data/pigmint-watcher.service" \
    > "$HOME/.config/systemd/user/pigmint-watcher.service"

if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "$HOME/.local/share/applications" || true
fi

if [[ "${1:-}" == "--with-browser-policy" ]]; then
    echo "Installing privileged browser policy helper (requires sudo)..."
    sudo install -m 0755 "$ROOT_DIR/scripts/pigmint-browser-policy" /usr/local/bin/pigmint-browser-policy

    TMP_SUDOERS="$(mktemp)"
    trap 'rm -f "$TMP_SUDOERS"' EXIT
    cat > "$TMP_SUDOERS" <<EOF
${USER} ALL=(root) NOPASSWD: /usr/local/bin/pigmint-browser-policy [0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f] dark, /usr/local/bin/pigmint-browser-policy [0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f] light, /usr/local/bin/pigmint-browser-policy --clear
EOF
    sudo visudo -cf "$TMP_SUDOERS"
    sudo install -m 0440 -o root -g root "$TMP_SUDOERS" /etc/sudoers.d/pigmint-browser-policy
    rm -f "$TMP_SUDOERS"
    trap - EXIT
fi

echo "Done! Run '${PIGMINT_GUI_BIN}' or '${PIGMINT_BIN} apply /path/to/wallpaper.jpg'."
if [[ ":$PATH:" != *":$HOME/.local/bin:"* ]]; then
    echo "Note: Add \$HOME/.local/bin to your PATH to invoke 'pigmint' directly from a terminal."
fi
