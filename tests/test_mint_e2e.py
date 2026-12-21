"""End-to-end integration tests running inside the Linux Mint 22.3 Cinnamon Docker container."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from pigmint.config import PigmintConfig
from pigmint.engine import PigmintEngine
from pigmint.gsettings import GSettingsClient
from pigmint.state import PigmintPaths, load_state
from tests.conftest import (
    generate_nordic_snow,
    generate_ocean_forest,
    generate_sunset_cyber,
)

pytestmark = pytest.mark.skipif(
    os.environ.get("PIGMINT_DOCKER_E2E") != "1",
    reason="Linux Mint Docker E2E test (run via docker/run-e2e.sh with PIGMINT_DOCKER_E2E=1)",
)


def _snap(shot_dir: Path, name: str) -> Path:
    shot_dir.mkdir(parents=True, exist_ok=True)
    out = shot_dir / name
    subprocess.run(["scrot", "-o", str(out)], check=True, timeout=10)
    assert out.is_file() and out.stat().st_size > 10_000
    return out


def _arrange_windows() -> None:
    """Position Nemo, GNOME Terminal, and Xed neatly while keeping wallpaper & panel visible."""
    if not shutil.which("wmctrl"):
        return
    res = subprocess.run(["wmctrl", "-l"], capture_output=True, text=True, check=False)
    if res.returncode != 0:
        return
    for line in res.stdout.splitlines():
        parts = line.split(None, 3)
        if len(parts) < 4:
            continue
        wid, title = parts[0], parts[3].lower()
        if "desktop" in title:
            continue
        # Unmaximize first so -e move/resize works cleanly in Muffin
        subprocess.run(["wmctrl", "-i", "-r", wid, "-b", "remove,maximized_vert,maximized_horz"], check=False)
        if "terminal" in title:
            subprocess.run(["wmctrl", "-i", "-r", wid, "-e", "0,28,28,585,320"], check=False)
        elif "xed" in title or "pigmint_xed_sample" in title:
            subprocess.run(["wmctrl", "-i", "-r", wid, "-e", "0,28,376,585,345"], check=False)
        elif "mint" in title or "nemo" in title or "home" in title or "files" in title:
            subprocess.run(["wmctrl", "-i", "-r", wid, "-e", "0,645,28,605,400"], check=False)


def _reopen_xed(demo_procs: list[subprocess.Popen[bytes]]) -> None:
    """Re-open Xed cleanly so GtkSourceStyleSchemeManager loads newly written pigmint.xml."""
    if not shutil.which("xed"):
        return
    remaining: list[subprocess.Popen[bytes]] = []
    for p in demo_procs:
        args = getattr(p, "args", [])
        if args and "xed" in str(args[0]):
            if p.poll() is None:
                p.kill()
                p.wait(timeout=3)
        else:
            remaining.append(p)
    demo_procs[:] = remaining
    subprocess.run(["pkill", "-9", "-x", "xed"], check=False)
    time.sleep(0.4)
    sample_py = Path("/tmp/pigmint_xed_sample.py")
    demo_procs.append(subprocess.Popen(["xed", str(sample_py)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
    time.sleep(1.8)
    _arrange_windows()


def _launch_demo_apps() -> list[subprocess.Popen[bytes]]:
    procs: list[subprocess.Popen[bytes]] = []
    if shutil.which("nemo"):
        procs.append(subprocess.Popen(["nemo", str(Path.home())], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
    if shutil.which("gnome-terminal"):
        procs.append(
            subprocess.Popen(
                [
                    "gnome-terminal",
                    "--geometry=68x16+30+30",
                    "--",
                    "bash",
                    "-c",
                    "ls -la --color=always; echo 'PIGMINT LIVE TERMINAL'; sleep 180",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        )
    if shutil.which("xed"):
        sample_py = Path("/tmp/pigmint_xed_sample.py")
        sample_py.write_text(
            'def greet(name: str) -> str:\n    # Highlighted inside Mint Xed\n    return f"Hello {name}!"\n',
            encoding="utf-8",
        )
        procs.append(subprocess.Popen(["xed", str(sample_py)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
    time.sleep(3.5)
    _arrange_windows()
    time.sleep(0.5)
    return procs


@pytest.mark.mint_e2e
def test_linux_mint_cinnamon_full_e2e() -> None:
    shot_dir = Path(os.environ.get("PIGMINT_SCREENSHOT_DIR", "/workspace/docker/screenshots"))
    wp_dir = Path.home() / "Pictures" / "Wallpapers"
    wp_dir.mkdir(parents=True, exist_ok=True)
    # Seed visible home folders so Nemo clearly showcases Mint-Y folder icon recoloring
    for folder_name in ("Documents", "Downloads", "Music", "Pictures", "Videos"):
        (Path.home() / folder_name).mkdir(parents=True, exist_ok=True)

    sunset = generate_sunset_cyber(wp_dir / "sunset_cyber.png", size=(1280, 800))
    ocean = generate_ocean_forest(wp_dir / "ocean_forest.png", size=(1280, 800))
    snow = generate_nordic_snow(wp_dir / "nordic_snow.png", size=(1280, 800))

    # Create a real Firefox profile in the container
    if shutil.which("firefox"):
        subprocess.run(
            ["firefox", "--headless", "-CreateProfile", "default-release"],
            timeout=25,
            check=False,
        )

    # Seed container-local Helium browser profile & Ghostty config
    home = Path.home()
    helium_pref = home / ".config" / "net.imput.helium" / "Default" / "Preferences"
    helium_pref.parent.mkdir(parents=True, exist_ok=True)
    helium_pref.write_text(json.dumps({"browser": {"theme": {}}}), encoding="utf-8")

    ghostty_cfg = home / ".config" / "ghostty" / "config"
    ghostty_cfg.parent.mkdir(parents=True, exist_ok=True)
    ghostty_cfg.write_text("font-size = 13\n", encoding="utf-8")

    gs = GSettingsClient()
    assert gs.has_schema("org.cinnamon.theme"), "Expected Cinnamon gsettings schema inside Mint container"
    assert Path("/usr/share/themes/Mint-Y-Dark").is_dir()
    assert Path("/usr/share/icons/Mint-Y/places").is_dir()

    demo_procs = _launch_demo_apps()
    try:
        _snap(shot_dir, "01_baseline_mint.png")

        paths = PigmintPaths.from_env()
        engine = PigmintEngine(paths=paths, config=PigmintConfig(), gsettings=gs)

        # 1. Sunset cyber -> dark theme, warm coral-orange accent
        rep1 = engine.apply(sunset)
        assert rep1.ok, f"Failures: {rep1.results}"
        assert rep1.palette.mode == "dark"
        _reopen_xed(demo_procs)
        time.sleep(1.5)
        assert gs.get("org.cinnamon.theme", "name") == rep1.theme_name
        assert gs.get("org.cinnamon.desktop.interface", "gtk-theme") == rep1.theme_name
        assert gs.get("org.cinnamon.desktop.interface", "icon-theme") == rep1.icon_theme_name
        assert gs.get("org.x.editor.preferences.editor", "scheme") == "pigmint"
        assert (paths.current_dir / "colors.toml").is_file()
        assert (paths.current_dir / "chromium-policy.json").is_file()

        # Verify Helium policy + Preferences + Ghostty auto-wiring + Firefox inside Mint container
        assert Path("/etc/chromium/policies/managed/pigmint-color.json").is_file()
        assert Path("/etc/helium/policies/managed/pigmint-color.json").is_file()
        helium_data = json.loads(helium_pref.read_text(encoding="utf-8"))
        assert "user_color2" in helium_data["browser"]["theme"]
        assert helium_data["browser"]["theme"]["color_scheme2"] == 2
        assert (home / ".config" / "ghostty" / "themes" / "pigmint").is_file()
        assert "theme = pigmint" in ghostty_cfg.read_text(encoding="utf-8")

        _snap(shot_dir, "02_sunset_dark.png")

        # 2. Ocean forest -> monotonic generation advances so Muffin/GTK never serve stale cache
        rep2 = engine.apply(ocean)
        assert rep2.ok
        assert rep2.theme_name != rep1.theme_name
        assert rep2.icon_theme_name != rep1.icon_theme_name
        _reopen_xed(demo_procs)
        time.sleep(1.5)
        _snap(shot_dir, "03_ocean_teal.png")

        # 3. Nordic snow -> auto-detects light mode
        rep3 = engine.apply(snow)
        assert rep3.ok
        assert rep3.palette.mode == "light"
        assert gs.get("org.x.apps.portal", "color-scheme") == "prefer-light"
        helium_light = json.loads(helium_pref.read_text(encoding="utf-8"))
        assert helium_light["browser"]["theme"]["color_scheme2"] == 1
        _reopen_xed(demo_procs)
        time.sleep(1.5)
        _snap(shot_dir, "04_nordic_light.png")

        # 4. Live wallpaper watcher reacts when Mint's picture-uri is changed externally
        watch_proc = subprocess.Popen(
            [sys.executable, "-m", "pigmint", "watch", "--debounce", "200"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            time.sleep(1.5)
            gs.set("org.cinnamon.desktop.background", "picture-uri", sunset.as_uri())
            deadline = time.time() + 12.0
            switched = False
            while time.time() < deadline:
                st = load_state(paths)
                if st.get("wallpaper") and Path(str(st["wallpaper"])).name == "sunset_cyber.png":
                    switched = True
                    break
                time.sleep(0.3)
            assert switched, "pigmint watch did not react to gsettings picture-uri change"
        finally:
            watch_proc.terminate()
            watch_proc.wait(timeout=5)

        # 5. Reset restores Mint defaults & cleans Ghostty/Firefox/GTK markers
        res = engine.reset()
        assert len(res["restored_keys"]) >= 4
        time.sleep(1.5)
        assert not (gs.get("org.cinnamon.theme", "name") or "").startswith("Pigmint")
        assert ghostty_cfg.read_text(encoding="utf-8") == "font-size = 13\n"
        assert not (home / ".config" / "ghostty" / "themes" / "pigmint").exists()
        _snap(shot_dir, "05_after_reset.png")

        # 6. Pigmint GTK3 GUI renders cleanly and previews live swatches
        import gi

        gi.require_version("Gtk", "3.0")
        from gi.repository import GLib, Gtk
        from pigmint.gui import PigmintWindow

        win = PigmintWindow(initial_wallpaper=sunset)
        win.show()

        def _capture_and_quit() -> bool:
            _snap(shot_dir, "06_pigmint_gui.png")
            Gtk.main_quit()
            return False

        GLib.timeout_add(1600, _capture_and_quit)
        Gtk.main()
        assert (shot_dir / "06_pigmint_gui.png").is_file()
    finally:
        for p in demo_procs:
            if p.poll() is None:
                p.terminate()
