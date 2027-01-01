"""Environment & target diagnostics for `pigmint doctor`."""

from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Optional

from pigmint import __version__
from pigmint.config import PigmintConfig
from pigmint.gsettings import GSettingsClient
from pigmint.state import PigmintPaths, load_state
from pigmint.targets.antigravity import _cli_dir as agy_cli_dir
from pigmint.targets.antigravity import _resolve_gemini_dir
from pigmint.targets.browsers import (
    _chromium_data_roots,
    _discover_firefox_profiles,
    _get_managed_policy_dirs,
)
from pigmint.targets.icons import discover_icon_bases
from pigmint.targets.t3code import _is_t3code_detected, _resolve_userdata_dir
from pigmint.watcher import is_watcher_running


def _is_autostart_enabled(paths: PigmintPaths) -> bool:
    autostart_file = paths.config_dir.parent / "autostart" / "pigmint-watcher.desktop"
    if not autostart_file.is_file():
        return False
    try:
        text = autostart_file.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return False
    for line in text.splitlines():
        if line.strip().startswith("X-GNOME-Autostart-enabled="):
            return line.split("=", 1)[1].strip().lower() != "false"
    return True


def _has_module(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def _check_policy_helper() -> Dict[str, object]:
    helper = Path("/usr/local/bin/pigmint-browser-policy")
    managed_dirs = [str(d) for d in _get_managed_policy_dirs() if d.is_dir()]
    writable_dirs = [d for d in managed_dirs if os.access(d, os.W_OK)]
    helper_installed = helper.is_file()
    sudo_nopass = False
    if helper_installed and shutil.which("sudo"):
        try:
            res = subprocess.run(
                ["sudo", "-n", "-l", str(helper), "--clear"],
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
            sudo_nopass = res.returncode == 0
        except (OSError, subprocess.SubprocessError):
            sudo_nopass = False
    ready = bool(writable_dirs) or (helper_installed and sudo_nopass)
    return {
        "ready": ready,
        "helper_installed": helper_installed,
        "sudo_nopass": sudo_nopass,
        "managed_dirs": managed_dirs,
    }


def _detect_apps(paths: PigmintPaths) -> List[Dict[str, object]]:
    home = paths.home
    xdg = paths.config_dir.parent
    apps: List[Dict[str, object]] = []

    def add(name: str, detected: bool, detail: str) -> None:
        apps.append({"name": name, "detected": detected, "detail": detail})

    # Browsers
    ff_profiles = _discover_firefox_profiles(home)
    add("firefox", bool(ff_profiles), f"{len(ff_profiles)} profile(s)" if ff_profiles else "not detected")

    found_chrom: List[str] = []
    for label, root in _chromium_data_roots(paths):
        if root.is_dir() and label not in found_chrom:
            found_chrom.append(label)
    add("chromium/helium", bool(found_chrom), ", ".join(found_chrom) if found_chrom else "not detected")

    # Terminals
    ghostty_present = bool(shutil.which("ghostty")) or (xdg / "ghostty").is_dir() or (
        home / ".var" / "app" / "com.mitchellh.ghostty"
    ).is_dir()
    add("ghostty", ghostty_present, "detected" if ghostty_present else "not detected")

    gterm_present = bool(shutil.which("gnome-terminal"))
    add("gnome-terminal", gterm_present, "detected" if gterm_present else "not detected")

    kitty_present = bool(shutil.which("kitty")) or (xdg / "kitty").is_dir()
    add("kitty", kitty_present, "detected" if kitty_present else "not detected")

    alacritty_present = bool(shutil.which("alacritty")) or (xdg / "alacritty").is_dir()
    add("alacritty", alacritty_present, "detected" if alacritty_present else "not detected")

    # Editors & AI coding tools
    xed_present = bool(shutil.which("xed"))
    add("xed", xed_present, "detected" if xed_present else "not detected")

    vscode_hits = [
        lbl
        for lbl, d in (
            ("VS Code", xdg / "Code" / "User"),
            ("VSCodium", xdg / "VSCodium" / "User"),
        )
        if d.is_dir()
    ]
    add("vscode", bool(vscode_hits), ", ".join(vscode_hits) if vscode_hits else "not detected")

    zed_present = bool(shutil.which("zed")) or (xdg / "zed").is_dir()
    add("zed", zed_present, "detected" if zed_present else "not detected")

    t3_dir = _resolve_userdata_dir(paths)
    t3_present = _is_t3code_detected(paths, t3_dir)
    add("t3code", t3_present, str(t3_dir) if t3_present else "not detected")

    gemini_dir = _resolve_gemini_dir(paths)
    agy_app = gemini_dir.is_dir()
    agy_cli = agy_cli_dir(paths).is_dir()
    agy_parts = [p for p, ok in (("App plugin", agy_app), ("CLI", agy_cli)) if ok]
    add("antigravity", bool(agy_parts), ", ".join(agy_parts) if agy_parts else "not detected")

    # Utilities
    obsidian_cfg = xdg / "obsidian" / "obsidian.json"
    add("obsidian", obsidian_cfg.is_file(), "detected" if obsidian_cfg.is_file() else "not detected")

    btop_present = bool(shutil.which("btop")) or (xdg / "btop").is_dir()
    add("btop", btop_present, "detected" if btop_present else "not detected")

    qt_hits = [q for q in ("qt5ct", "qt6ct") if shutil.which(q) or (xdg / q).is_dir()]
    add("qtct", bool(qt_hits), ", ".join(qt_hits) if qt_hits else "not detected")

    return apps


def run_doctor(
    paths: PigmintPaths,
    *,
    system_themes_dir: Path = Path("/usr/share/themes"),
    system_icons_dir: Path = Path("/usr/share/icons"),
    gsettings: Optional[GSettingsClient] = None,
) -> Dict[str, object]:
    """Collect a structured health & environment report for Pigmint."""
    client = gsettings or GSettingsClient()
    state = load_state(paths)
    config = PigmintConfig.load(paths.config_file)

    checks: List[Dict[str, str]] = []
    recommendations: List[str] = []

    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    checks.append({"name": "python", "status": "ok", "detail": py_ver})

    has_pil = _has_module("PIL")
    checks.append({"name": "pillow", "status": "ok" if has_pil else "fail", "detail": "installed" if has_pil else "missing"})
    if not has_pil:
        recommendations.append("Install Pillow: sudo apt install -y python3-pil")

    has_gi = False
    if _has_module("gi"):
        try:
            import gi  # type: ignore[import-not-found]

            gi.require_version("Gtk", "3.0")
            has_gi = True
        except Exception:
            has_gi = False
    checks.append(
        {
            "name": "gtk3_gui",
            "status": "ok" if has_gi else "warn",
            "detail": "GTK 3.0 & PyGObject available" if has_gi else "python3-gi / gir1.2-gtk-3.0 missing (CLI still works)",
        }
    )
    if not has_gi:
        recommendations.append("Enable GTK3 Studio GUI: sudo apt install -y python3-gi gir1.2-gtk-3.0")

    has_gsettings = bool(shutil.which("gsettings"))
    checks.append(
        {
            "name": "gsettings",
            "status": "ok" if has_gsettings else "warn",
            "detail": "available" if has_gsettings else "not found on PATH",
        }
    )

    has_dconf = bool(shutil.which("dconf"))
    checks.append(
        {
            "name": "dconf",
            "status": "ok" if has_dconf else "warn",
            "detail": "available" if has_dconf else "missing (needed for GNOME Terminal theming)",
        }
    )
    if not has_dconf:
        recommendations.append("Install dconf-cli for GNOME Terminal support: sudo apt install -y dconf-cli")

    has_stdbuf = bool(shutil.which("stdbuf"))
    checks.append(
        {
            "name": "stdbuf",
            "status": "ok" if has_stdbuf else "info",
            "detail": "available (instant Auto-Watch)" if has_stdbuf else "not found (2s poll fallback active)",
        }
    )

    mint_y = (system_themes_dir / "Mint-Y").is_dir()
    mint_y_dark = (system_themes_dir / "Mint-Y-Dark").is_dir()
    if mint_y and mint_y_dark:
        checks.append({"name": "mint_themes", "status": "ok", "detail": "Mint-Y & Mint-Y-Dark found"})
    elif mint_y or mint_y_dark:
        checks.append({"name": "mint_themes", "status": "warn", "detail": "partial Mint-Y installation"})
    else:
        checks.append(
            {
                "name": "mint_themes",
                "status": "warn",
                "detail": f"Mint-Y not found in {system_themes_dir} (fallback CSS active)",
            }
        )
        recommendations.append("Install mint-themes for native Mint-Y controls: sudo apt install -y mint-themes")

    icon_bases = discover_icon_bases(system_icons_dir=system_icons_dir, home=paths.home)
    checks.append(
        {
            "name": "icon_bases",
            "status": "ok" if icon_bases else "warn",
            "detail": ", ".join(icon_bases[:6]) if icon_bases else "none discovered",
        }
    )

    policy = _check_policy_helper()
    if policy["ready"]:
        checks.append(
            {
                "name": "browser_policy",
                "status": "ok",
                "detail": "live Helium/Chromium policy updates ready",
            }
        )
    else:
        checks.append(
            {
                "name": "browser_policy",
                "status": "info",
                "detail": "policy helper not active (Preferences fallback used)",
            }
        )
        recommendations.append("Enable live Helium/Chromium theme updates by running: ./install.sh")

    watcher_running = is_watcher_running(paths)
    watcher_autostart = _is_autostart_enabled(paths)
    checks.append(
        {
            "name": "auto_watch",
            "status": "ok" if watcher_running else "info",
            "detail": f"{'running' if watcher_running else 'stopped'} (autostart: {'on' if watcher_autostart else 'off'})",
        }
    )

    cinnamon_theme = client.get("org.cinnamon.theme", "name") if has_gsettings else None
    gtk_theme = client.get("org.cinnamon.desktop.interface", "gtk-theme") if has_gsettings else None
    icon_theme = client.get("org.cinnamon.desktop.interface", "icon-theme") if has_gsettings else None

    apps = _detect_apps(paths)
    ok = all(c["status"] != "fail" for c in checks)

    return {
        "ok": ok,
        "version": __version__,
        "checks": checks,
        "apps": apps,
        "desktop": {
            "cinnamon_theme": cinnamon_theme,
            "gtk_theme": gtk_theme,
            "icon_theme": icon_theme,
            "active_pigmint_theme": state.get("active_theme_name"),
            "configured_icon_base": config.icon_base,
        },
        "recommendations": recommendations,
    }


def format_doctor_report(report: Dict[str, object]) -> str:
    """Format a doctor report dictionary into a clean terminal summary."""
    lines = [f"Pigmint Doctor (v{report['version']})", ""]
    lines.append("Environment:")
    tag_map = {"ok": "OK  ", "info": "INFO", "warn": "WARN", "fail": "FAIL"}
    for item in report["checks"]:  # type: ignore[index]
        tag = tag_map.get(str(item["status"]), "INFO")
        lines.append(f"  [{tag}] {item['name']:<15} {item['detail']}")

    desktop = report["desktop"]  # type: ignore[index]
    lines.append("")
    lines.append("Desktop State:")
    lines.append(f"  Cinnamon theme : {desktop.get('cinnamon_theme') or '-'}")
    lines.append(f"  GTK theme      : {desktop.get('gtk_theme') or '-'}")
    lines.append(f"  Icon theme     : {desktop.get('icon_theme') or '-'}")
    lines.append(f"  Icon base cfg  : {desktop.get('configured_icon_base') or 'auto'}")

    lines.append("")
    lines.append("Detected Targets:")
    for app in report["apps"]:  # type: ignore[index]
        tag = "YES " if app["detected"] else " -  "
        lines.append(f"  [{tag}] {app['name']:<15} {app['detail']}")

    recs = report.get("recommendations") or []
    if recs:
        lines.append("")
        lines.append("Suggestions:")
        for rec in recs:
            lines.append(f"  - {rec}")
    else:
        lines.append("")
        lines.append("All core checks passed — Pigmint is ready.")
    return "\n".join(lines)
