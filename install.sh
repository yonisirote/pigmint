#!/usr/bin/env bash
set -euo pipefail

if [[ "${EUID}" -eq 0 ]]; then
    echo "Error: Do not run install.sh with sudo/root. Run as your normal desktop user." >&2
    echo "       Browser policy helper is installed by default; pass --no-browser-policy to skip it." >&2
    exit 1
fi

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

INSTALL_BROWSER_POLICY=1
for arg in "$@"; do
    case "$arg" in
        -h|--help)
            cat <<'EOF'
Usage: ./install.sh [OPTIONS]

Install Pigmint Theme Studio, CLI, Mint launchers, and optional browser policy helper.

Options:
  --no-browser-policy    Skip installing the sudoers helper for live Helium/Chromium updates
  --with-browser-policy  Install the browser policy helper (default)
  -h, --help             Show this help message
EOF
            exit 0
            ;;
        --no-browser-policy)
            INSTALL_BROWSER_POLICY=0
            ;;
        --with-browser-policy)
            # Backwards-compatible alias; the helper is installed by default.
            INSTALL_BROWSER_POLICY=1
            ;;
        *)
            echo "Warning: ignoring unknown option '$arg'." >&2
            ;;
    esac
done

MISSING_APT=()
if ! python3 -c "import gi; gi.require_version('Gtk', '3.0')" >/dev/null 2>&1; then
    MISSING_APT+=(python3-gi gir1.2-gtk-3.0)
fi
if ! command -v dconf >/dev/null 2>&1; then
    MISSING_APT+=(dconf-cli)
fi
if [[ "${#MISSING_APT[@]}" -gt 0 ]]; then
    echo "Note: optional system packages missing (${MISSING_APT[*]})." >&2
    echo "      Install them for GTK3 Studio GUI & GNOME Terminal support:" >&2
    echo "      sudo apt update && sudo apt install -y ${MISSING_APT[*]}" >&2
fi

if ! python3 -m pip --version >/dev/null 2>&1; then
    echo "Error: python3-pip is not installed." >&2
    echo "Install prerequisites on Linux Mint with:" >&2
    echo "  sudo apt update && sudo apt install -y python3-pip python3-pil python3-gi gir1.2-gtk-3.0" >&2
    exit 1
fi

CURRENT_USER="${USER:-$(id -un)}"
echo "Installing Pigmint for current user (${CURRENT_USER})..."
PIP_INSTALL_ARGS=(--user)
if python3 -m pip install --help 2>/dev/null | grep -q -- "--break-system-packages"; then
    PIP_INSTALL_ARGS+=(--break-system-packages)
fi
python3 -m pip install "${PIP_INSTALL_ARGS[@]}" -e "$ROOT_DIR"

PIGMINT_BIN="$HOME/.local/bin/pigmint"
PIGMINT_GUI_BIN="$HOME/.local/bin/pigmint-gui"
if [[ ! -x "$PIGMINT_BIN" ]] && command -v pigmint >/dev/null 2>&1; then
    PIGMINT_BIN="$(command -v pigmint)"
fi
if [[ ! -x "$PIGMINT_GUI_BIN" ]] && command -v pigmint-gui >/dev/null 2>&1; then
    PIGMINT_GUI_BIN="$(command -v pigmint-gui)"
fi

mkdir -p "$HOME/.local/share/applications" "$HOME/.config/autostart" "$HOME/.config/systemd/user" \
    "$HOME/.local/share/icons/hicolor/scalable/apps"

if [[ -f "$ROOT_DIR/favicon.svg" ]]; then
    cp "$ROOT_DIR/favicon.svg" "$HOME/.local/share/icons/hicolor/scalable/apps/pigmint.svg"
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
    gtk-update-icon-cache -f -t "$HOME/.local/share/icons/hicolor" >/dev/null 2>&1 || true
fi

safe_replace() {
    python3 - "$1" "$2" "$3" "$4" <<'PYSCRIPT'
import re
import sys
from pathlib import Path

src, dst, pattern, replacement = sys.argv[1:5]
text = Path(src).read_text(encoding="utf-8")
out = []
for line in text.splitlines(keepends=True):
    ending = "\n" if line.endswith("\n") else ""
    body = line[:-1] if ending else line
    if re.fullmatch(pattern, body):
        body = re.sub(pattern, lambda _m: replacement, body)
    out.append(body + ending)
Path(dst).write_text("".join(out), encoding="utf-8")
PYSCRIPT
}

quote_desktop_arg() {
    local arg="$1"
    if [[ "$arg" == *[[:space:]]* ]]; then
        printf '"%s"' "${arg//\"/\\\"}"
    else
        printf '%s' "$arg"
    fi
}

PIGMINT_BIN_EXEC="$(quote_desktop_arg "$PIGMINT_BIN")"
PIGMINT_GUI_BIN_EXEC="$(quote_desktop_arg "$PIGMINT_GUI_BIN")"

safe_replace "$ROOT_DIR/data/pigmint.desktop" "$HOME/.local/share/applications/pigmint.desktop" \
    '^Exec=pigmint-gui$' "Exec=${PIGMINT_GUI_BIN_EXEC}"

AUTOSTART_FILE="$HOME/.config/autostart/pigmint-watcher.desktop"
AUTOSTART_WAS_DISABLED=0
if [[ -f "$AUTOSTART_FILE" ]] && grep -q '^X-GNOME-Autostart-enabled=false' "$AUTOSTART_FILE"; then
    AUTOSTART_WAS_DISABLED=1
fi
safe_replace "$ROOT_DIR/data/pigmint-watcher.desktop" "$AUTOSTART_FILE" \
    '^Exec=pigmint watch$' "Exec=${PIGMINT_BIN_EXEC} watch"
if [[ "$AUTOSTART_WAS_DISABLED" -eq 1 ]]; then
    safe_replace "$AUTOSTART_FILE" "$AUTOSTART_FILE" \
        '^X-GNOME-Autostart-enabled=true$' "X-GNOME-Autostart-enabled=false"
fi

safe_replace "$ROOT_DIR/data/pigmint-watcher.service" "$HOME/.config/systemd/user/pigmint-watcher.service" \
    '^ExecStart=.*$' "ExecStart=${PIGMINT_BIN_EXEC} watch"

if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "$HOME/.local/share/applications" || true
fi

if [[ "$INSTALL_BROWSER_POLICY" -eq 1 ]]; then
    echo "Installing privileged browser policy helper (requires sudo)..."
    if sudo install -m 0755 "$ROOT_DIR/scripts/pigmint-browser-policy" /usr/local/bin/pigmint-browser-policy \
        && sudo mkdir -p /etc/helium/policies/managed /etc/chromium/policies/managed \
        && sudo chmod 0755 /etc/helium/policies/managed /etc/chromium/policies/managed; then
        TMP_SUDOERS="$(mktemp)"
        trap 'rm -f "$TMP_SUDOERS"' EXIT
        cat > "$TMP_SUDOERS" <<EOF
${CURRENT_USER} ALL=(root) NOPASSWD: /usr/local/bin/pigmint-browser-policy [0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f] dark, /usr/local/bin/pigmint-browser-policy [0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f][0-9a-f] light, /usr/local/bin/pigmint-browser-policy --clear
EOF
        if sudo visudo -cf "$TMP_SUDOERS" >/dev/null \
            && sudo install -m 0440 -o root -g root "$TMP_SUDOERS" /etc/sudoers.d/pigmint-browser-policy; then
            rm -f "$TMP_SUDOERS"
            trap - EXIT
            echo "Browser policy helper installed (live Helium/Chromium updates enabled)."
        else
            rm -f "$TMP_SUDOERS"
            trap - EXIT
            echo "Warning: could not install the sudoers rule for the browser policy helper." >&2
            echo "         Helium/Chromium will still be themed via Preferences; re-run ./install.sh to enable live updates." >&2
        fi
    else
        echo "Warning: browser policy helper was not installed (sudo failed or was cancelled)." >&2
        echo "         Helium/Chromium will still be themed via Preferences; re-run ./install.sh to enable live updates." >&2
    fi
fi

echo "Done! Launch Studio with '${PIGMINT_GUI_BIN}', check setup with '${PIGMINT_BIN} doctor', or apply via '${PIGMINT_BIN} apply /path/to/wallpaper.jpg'."
if [[ ":$PATH:" != *":$HOME/.local/bin:"* ]]; then
    echo "Note: Add \$HOME/.local/bin to your PATH to invoke 'pigmint' directly from a terminal."
fi
