#!/usr/bin/env bash
set -euo pipefail

MODE="vnc"
CMD_ARGS=()
if [[ "${1:-}" == "--exec" ]]; then
    MODE="exec"
    shift
    CMD_ARGS=("$@")
elif [[ "${1:-}" == "--vnc" ]]; then
    MODE="vnc"
    shift
fi

export DISPLAY="${DISPLAY:-:99}"
export LANG="${LANG:-en_US.UTF-8}"
export LC_ALL="${LC_ALL:-en_US.UTF-8}"
export LIBGL_ALWAYS_SOFTWARE=1
export CINNAMON_SOFTWARE_RENDERING=1
export CLUTTER_PAINT=disable-clipped-redraws:disable-culling
export MUFFIN_NO_SHADOWS=1
export XDG_SESSION_TYPE=x11
export XDG_CURRENT_DESKTOP=X-Cinnamon
export DESKTOP_SESSION=cinnamon
export XDG_RUNTIME_DIR="/tmp/runtime-$(id -u)"
mkdir -p "$XDG_RUNTIME_DIR"
chmod 0700 "$XDG_RUNTIME_DIR"

# Install editable pigmint into user site-packages or use PYTHONPATH=/workspace
export PYTHONPATH="/workspace:${PYTHONPATH:-}"

# Ensure no stale X lock remains
DISP_NUM="${DISPLAY#:}"
rm -f "/tmp/.X${DISP_NUM}-lock" "/tmp/.X11-unix/X${DISP_NUM}" 2>/dev/null || true

VNC_RES="${VNC_RESOLUTION:-1280x800}"
Xvfb "$DISPLAY" -screen 0 "${VNC_RES}x24" -ac +extension GLX +render -noreset >/tmp/xvfb.log 2>&1 &
XVFB_PID=$!

cleanup() {
    set +e
    for p in "${WEBSOCKIFY_PID:-}" "${VNC_PID:-}" "${CINNAMON_PID:-}" "${CSD_PID:-}" "${XVFB_PID:-}"; do
        if [[ -n "$p" ]] && kill -0 "$p" 2>/dev/null; then
            kill "$p" 2>/dev/null || true
        fi
    done
}
trap cleanup EXIT

for _ in $(seq 1 50); do
    if xdpyinfo -display "$DISPLAY" >/dev/null 2>&1; then
        break
    fi
    sleep 0.1
done

find_csd_xsettings() {
    local candidate
    for candidate in \
        /usr/libexec/csd-xsettings \
        /usr/lib/cinnamon-settings-daemon/csd-xsettings \
        /usr/lib/x86_64-linux-gnu/cinnamon-settings-daemon/csd-xsettings; do
        if [[ -x "$candidate" ]]; then
            echo "$candidate"
            return 0
        fi
    done
    return 1
}

seed_demo_workspace() {
    mkdir -p "$HOME/Desktop" "$HOME/Documents" "$HOME/Downloads" "$HOME/Music" "$HOME/Pictures/Wallpapers" "$HOME/Videos"
    mkdir -p "$HOME/.config/ghostty" "$HOME/.config/net.imput.helium/Default"

    if [[ ! -f "$HOME/.config/ghostty/config" ]]; then
        printf '# Demo Ghostty config for Pigmint container\nfont-size = 12\n' > "$HOME/.config/ghostty/config"
    fi
    if [[ ! -f "$HOME/.config/net.imput.helium/Default/Preferences" ]]; then
        printf '{"browser":{"theme":{}}}\n' > "$HOME/.config/net.imput.helium/Default/Preferences"
    fi
    if [[ ! -f "$HOME/Desktop/Pigmint.desktop" ]] && [[ -f /usr/share/applications/pigmint.desktop ]]; then
        cp /usr/share/applications/pigmint.desktop "$HOME/Desktop/Pigmint.desktop"
        chmod +x "$HOME/Desktop/Pigmint.desktop"
    fi

    python3 - <<'PY'
from pathlib import Path
from PIL import Image, ImageDraw

wp_dir = Path.home() / "Pictures" / "Wallpapers"
wp_dir.mkdir(parents=True, exist_ok=True)

def make_sunset(dest: Path) -> None:
    if dest.exists():
        return
    img = Image.new("RGB", (1280, 800))
    px = img.load()
    for y in range(800):
        t = y / 799
        r = int(18 + 185 * (t ** 1.4))
        g = int(14 + 62 * (t ** 1.8))
        b = int(42 + 88 * (1 - abs(t - 0.5) * 1.6))
        for x in range(1280):
            px[x, y] = (min(255, r), min(255, g), min(255, b))
    draw = ImageDraw.Draw(img)
    draw.ellipse((490, 210, 790, 510), fill=(255, 118, 56))
    draw.polygon([(0, 620), (340, 460), (680, 610), (1020, 430), (1280, 590), (1280, 800), (0, 800)], fill=(20, 14, 34))
    img.save(dest)

def make_ocean(dest: Path) -> None:
    if dest.exists():
        return
    img = Image.new("RGB", (1280, 800))
    px = img.load()
    for y in range(800):
        t = y / 799
        r = int(8 + 20 * t)
        g = int(44 + 135 * (1 - abs(t - 0.45)))
        b = int(68 + 125 * (1 - t * 0.45))
        for x in range(1280):
            px[x, y] = (min(255, r), min(255, g), min(255, b))
    draw = ImageDraw.Draw(img)
    draw.ellipse((860, 120, 1080, 340), fill=(56, 232, 198))
    draw.polygon([(0, 580), (420, 440), (840, 590), (1280, 470), (1280, 800), (0, 800)], fill=(10, 34, 38))
    img.save(dest)

def make_nordic(dest: Path) -> None:
    if dest.exists():
        return
    img = Image.new("RGB", (1280, 800))
    px = img.load()
    for y in range(800):
        t = y / 799
        r = int(218 + 30 * (1 - t))
        g = int(230 + 20 * (1 - t))
        b = int(244 + 10 * (1 - t))
        for x in range(1280):
            px[x, y] = (min(255, r), min(255, g), min(255, b))
    draw = ImageDraw.Draw(img)
    draw.polygon([(0, 610), (380, 310), (760, 580), (1050, 340), (1280, 540), (1280, 800), (0, 800)], fill=(86, 134, 210))
    draw.ellipse((180, 110, 360, 290), fill=(62, 112, 235))
    img.save(dest)

make_sunset(wp_dir / "sunset_cyber.png")
make_ocean(wp_dir / "ocean_forest.png")
make_nordic(wp_dir / "nordic_snow.png")
PY
}

run_session_inner() {
    local csd_bin=""
    # Pre-seed an XKB input source so Cinnamon doesn't query org.freedesktop.locale1 on a container without systemd/system-bus
    gsettings set org.cinnamon.desktop.input-sources sources "[('xkb', 'us')]" >/dev/null 2>&1 || true

    if [[ "$MODE" == "vnc" ]]; then
        seed_demo_workspace
        # Seed standard Linux Mint 22.3 defaults and disable software-rendered animations for snappy VNC
        gsettings set org.cinnamon.theme name "Mint-Y-Dark" >/dev/null 2>&1 || true
        gsettings set org.cinnamon.desktop.interface gtk-theme "Mint-Y-Dark" >/dev/null 2>&1 || true
        gsettings set org.cinnamon.desktop.interface icon-theme "Mint-Y" >/dev/null 2>&1 || true
        gsettings set org.cinnamon.desktop.wm.preferences theme "Mint-Y-Dark" >/dev/null 2>&1 || true
        gsettings set org.gnome.desktop.interface gtk-theme "Mint-Y-Dark" >/dev/null 2>&1 || true
        gsettings set org.gnome.desktop.interface icon-theme "Mint-Y" >/dev/null 2>&1 || true
        gsettings set org.cinnamon.desktop.interface enable-animations false >/dev/null 2>&1 || true
    fi

    if csd_bin="$(find_csd_xsettings)"; then
        "$csd_bin" >/tmp/csd-xsettings.log 2>&1 &
        CSD_PID=$!
    fi
    if [[ -x /usr/libexec/csd-background ]]; then
        /usr/libexec/csd-background >/tmp/csd-background.log 2>&1 &
        CSD_BG_PID=$!
    fi
    if command -v nemo-desktop >/dev/null 2>&1; then
        nemo-desktop >/tmp/nemo-desktop.log 2>&1 &
        NEMO_DESKTOP_PID=$!
    fi

    # Boot Cinnamon window manager & desktop shell
    cinnamon --replace >/tmp/cinnamon.log 2>&1 &
    CINNAMON_PID=$!

    # Wait up to 15s for org.Cinnamon on D-Bus
    local ready=0
    for _ in $(seq 1 75); do
        if dbus-send --session --dest=org.freedesktop.DBus --type=method_call --print-reply \
            /org/freedesktop/DBus org.freedesktop.DBus.NameHasOwner string:org.Cinnamon \
            2>/dev/null | grep -q "boolean true"; then
            ready=1
            break
        fi
        sleep 0.2
    done
    if [[ "$ready" -eq 0 ]]; then
        echo "Warning: org.Cinnamon did not appear on D-Bus within 15s; continuing anyway" >&2
    fi

    if [[ "$MODE" == "vnc" ]]; then
        local vnc_auth_args=("-nopw")
        if [[ -n "${VNC_PASSWORD:-}" ]]; then
            mkdir -p "$HOME/.vnc"
            x11vnc -storepasswd "$VNC_PASSWORD" "$HOME/.vnc/passwd" >/dev/null 2>&1
            chmod 600 "$HOME/.vnc/passwd"
            vnc_auth_args=("-rfbauth" "$HOME/.vnc/passwd")
        fi

        # Keep raw VNC loopback-only; expose cleanly through noVNC/websockify on 0.0.0.0:6080
        x11vnc -display "$DISPLAY" -localhost -forever -shared -wait 10 -defer 10 "${vnc_auth_args[@]}" -rfbport 5900 >/tmp/x11vnc.log 2>&1 &
        VNC_PID=$!

        for _ in $(seq 1 30); do
            if python3 -c "import socket; s=socket.create_connection(('127.0.0.1', 5900), 0.2); s.close()" 2>/dev/null; then
                break
            fi
            sleep 0.2
        done

        websockify --web=/usr/share/novnc 0.0.0.0:6080 localhost:5900 >/tmp/novnc.log 2>&1 &
        WEBSOCKIFY_PID=$!

        # Start Pigmint wallpaper watcher so setting a wallpaper in Nemo/Mint Settings auto-themes live
        pigmint watch >/tmp/pigmint-watch.log 2>&1 &
        WATCH_PID=$!

        if [[ "${PIGMINT_AUTO_LAUNCH_GUI:-1}" == "1" ]]; then
            pigmint-gui >/tmp/pigmint-gui.log 2>&1 &
        fi

        echo "Linux Mint Cinnamon noVNC ready on port 6080 (/vnc.html?autoconnect=true&resize=scale)"
        wait "$CINNAMON_PID" || sleep infinity
    else
        if [[ "$#" -eq 0 ]]; then
            echo "Error: --exec requires a command" >&2
            return 2
        fi
        "$@"
    fi
}

export MODE
export -f find_csd_xsettings seed_demo_workspace run_session_inner

dbus-run-session -- bash -c '
    set -euo pipefail
    CSD_PID=""
    CSD_BG_PID=""
    NEMO_DESKTOP_PID=""
    CINNAMON_PID=""
    VNC_PID=""
    WEBSOCKIFY_PID=""
    trap '\''for p in "${WEBSOCKIFY_PID:-}" "${VNC_PID:-}" "${CINNAMON_PID:-}" "${NEMO_DESKTOP_PID:-}" "${CSD_BG_PID:-}" "${CSD_PID:-}"; do [[ -n "$p" ]] && kill "$p" 2>/dev/null || true; done'\'' EXIT
    '"$(declare -f find_csd_xsettings seed_demo_workspace run_session_inner)"'
    run_session_inner "$@"
' _ "${CMD_ARGS[@]}"
