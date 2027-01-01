#!/usr/bin/env bash
set -euo pipefail

if [[ "${EUID}" -eq 0 ]]; then
    echo "Error: Do not run uninstall.sh with sudo/root. Run as your normal desktop user." >&2
    exit 1
fi

KEEP_THEME=0
PURGE=0
for arg in "$@"; do
    case "$arg" in
        -h|--help)
            cat <<'EOF'
Usage: ./uninstall.sh [OPTIONS]

Cleanly uninstall Pigmint for the current user.

Options:
  --keep-theme   Do not run `pigmint reset` before uninstalling
  --purge        Also delete Pigmint config, saved themes, state, and cache directories
  -h, --help     Show this help message
EOF
            exit 0
            ;;
        --keep-theme)
            KEEP_THEME=1
            ;;
        --purge)
            PURGE=1
            ;;
        *)
            echo "Warning: ignoring unknown option '$arg'." >&2
            ;;
    esac
done

XDG_CONFIG_DIR="${XDG_CONFIG_HOME:-$HOME/.config}"
XDG_DATA_DIR="${XDG_DATA_HOME:-$HOME/.local/share}"
XDG_STATE_DIR="${XDG_STATE_HOME:-$HOME/.local/state}"
XDG_CACHE_DIR="${XDG_CACHE_HOME:-$HOME/.cache}"

PIGMINT_BIN=""
if [[ -x "$HOME/.local/bin/pigmint" ]]; then
    PIGMINT_BIN="$HOME/.local/bin/pigmint"
elif command -v pigmint >/dev/null 2>&1; then
    PIGMINT_BIN="$(command -v pigmint)"
fi

echo "Stopping Pigmint wallpaper watcher (if running)..."
if command -v systemctl >/dev/null 2>&1; then
    systemctl --user disable --now pigmint-watcher.service >/dev/null 2>&1 || true
fi
python3 - <<'PY' >/dev/null 2>&1 || true
from pigmint.state import PigmintPaths
from pigmint.watcher import stop_watcher
stop_watcher(PigmintPaths.from_env())
PY

if [[ "$KEEP_THEME" -eq 0 ]]; then
    echo "Restoring original Linux Mint theme & app settings..."
    if [[ -n "$PIGMINT_BIN" ]]; then
        "$PIGMINT_BIN" reset || echo "Warning: pigmint reset reported an issue; continuing uninstall." >&2
    else
        python3 -m pigmint reset || true
    fi
fi

echo "Removing launchers, autostart entries, and icon..."
rm -f \
    "${XDG_DATA_DIR}/applications/pigmint.desktop" \
    "${XDG_CONFIG_DIR}/autostart/pigmint-watcher.desktop" \
    "${XDG_CONFIG_DIR}/systemd/user/pigmint-watcher.service" \
    "${XDG_DATA_DIR}/icons/hicolor/scalable/apps/pigmint.svg"

if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "${XDG_DATA_DIR}/applications" >/dev/null 2>&1 || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
    gtk-update-icon-cache -f -t "${XDG_DATA_DIR}/icons/hicolor" >/dev/null 2>&1 || true
fi

if [[ -f /usr/local/bin/pigmint-browser-policy ]]; then
    if [[ "$KEEP_THEME" -eq 0 ]]; then
        echo "Clearing managed browser policies..."
        sudo -n /usr/local/bin/pigmint-browser-policy --clear 2>/dev/null \
            || sudo /usr/local/bin/pigmint-browser-policy --clear \
            || echo "Warning: could not clear managed browser policies." >&2
    else
        echo "Note: --keep-theme kept managed browser policy files in /etc/*/policies/managed/." >&2
    fi
    echo "Removing privileged browser policy helper & sudoers rule (requires sudo)..."
    sudo rm -f /usr/local/bin/pigmint-browser-policy /etc/sudoers.d/pigmint-browser-policy \
        || echo "Warning: could not remove /usr/local/bin/pigmint-browser-policy or /etc/sudoers.d/pigmint-browser-policy." >&2
fi

echo "Uninstalling pigmint Python package..."
PIP_UNINSTALL_ARGS=(-y)
if python3 -m pip uninstall --help 2>/dev/null | grep -q -- "--break-system-packages"; then
    PIP_UNINSTALL_ARGS+=(--break-system-packages)
fi
python3 -m pip uninstall "${PIP_UNINSTALL_ARGS[@]}" pigmint >/dev/null 2>&1 || true

if [[ "$PURGE" -eq 1 ]]; then
    echo "Purging Pigmint config, saved themes, state, and cache..."
    rm -rf \
        "${XDG_CONFIG_DIR}/pigmint" \
        "${XDG_DATA_DIR}/pigmint" \
        "${XDG_STATE_DIR}/pigmint" \
        "${XDG_CACHE_DIR}/pigmint"
else
    echo "Preserved your config, saved themes, and state in ${XDG_CONFIG_DIR}/pigmint, ${XDG_DATA_DIR}/pigmint, and ${XDG_STATE_DIR}/pigmint (pass --purge to delete them)."
fi

echo "Pigmint uninstalled."
