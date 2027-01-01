"""Browser theming targets: Firefox (userChrome/userContent/user.js) and Helium/Chromium-family."""

from __future__ import annotations

import configparser
import json
import os
import re
import shutil
import socket
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from pigmint.oklab import hex_to_rgb, mix_oklab, oklch_to_rgb, rgb_to_argb_signed32, rgb_to_hex, rgb_to_oklch
from pigmint.palette import Palette
from pigmint.state import PigmintPaths
from pigmint.targets.base import (
    TargetContext,
    TargetResult,
    atomic_write_text,
    remove_marked_block,
    upsert_marked_block,
)
from pigmint.templates import render_named_template

_JS_START = "// >>> PIGMINT START >>>"
_JS_END = "// <<< PIGMINT END <<<"

_MANAGED_POLICY_DIRS = (
    Path("/etc/chromium/policies/managed"),
    Path("/etc/helium/policies/managed"),
    Path("/etc/opt/helium/policies/managed"),
    Path("/etc/opt/chrome/policies/managed"),
    Path("/etc/brave/policies/managed"),
    Path("/etc/opt/edge/policies/managed"),
)

_THEME_PREF_KEYS = ("user_color2", "color_variant2", "color_scheme2")


def _discover_firefox_profiles(home: Path) -> List[Path]:
    """Find Firefox profile directories from standard and Flatpak profiles.ini safely."""
    ini_candidates = [
        home / ".mozilla" / "firefox" / "profiles.ini",
        home / ".var" / "app" / "org.mozilla.firefox" / ".mozilla" / "firefox" / "profiles.ini",
    ]
    profiles: List[Path] = []
    for ini_path in ini_candidates:
        if not ini_path.is_file():
            continue
        parser = configparser.RawConfigParser()
        try:
            parser.read(ini_path, encoding="utf-8")
        except (configparser.Error, OSError):
            continue
        base_dir = ini_path.parent
        for section in parser.sections():
            if not section.startswith("Profile"):
                continue
            rel = parser.getboolean(section, "IsRelative", fallback=True)
            raw_path = parser.get(section, "Path", fallback="").strip()
            if not raw_path:
                continue
            prof_dir = (base_dir / raw_path) if rel else Path(raw_path)
            if prof_dir.is_dir() and prof_dir not in profiles:
                profiles.append(prof_dir)
    return profiles


def apply_firefox(ctx: TargetContext) -> TargetResult:
    """Apply Pigmint theme stylesheets and prefs to discovered Firefox profiles."""
    profiles = _discover_firefox_profiles(ctx.paths.home)
    if not profiles:
        return TargetResult(name="firefox", status="skipped", message="No Firefox profile found")
    if ctx.dry_run:
        return TargetResult(name="firefox", status="applied", message=f"Would theme {len(profiles)} Firefox profile(s)")

    chrome_css = render_named_template("firefox-chrome.css.tpl", ctx.palette, ctx.paths.user_templates_dir)
    content_css = render_named_template("firefox-content.css.tpl", ctx.palette, ctx.paths.user_templates_dir)
    dark_pref = 1 if ctx.palette.mode == "dark" else 0
    js_block = (
        'user_pref("toolkit.legacyUserProfileCustomizations.stylesheets", true);\n'
        f'user_pref("ui.systemUsesDarkTheme", {dark_pref});'
    )

    written: List[str] = []
    for prof in profiles:
        user_js = prof / "user.js"
        upsert_marked_block(user_js, js_block, start_marker=_JS_START, end_marker=_JS_END)

        chrome_dir = prof / "chrome"
        chrome_dir.mkdir(parents=True, exist_ok=True)
        pigmint_chrome = chrome_dir / "pigmint-chrome.css"
        pigmint_content = chrome_dir / "pigmint-content.css"
        atomic_write_text(pigmint_chrome, chrome_css)
        atomic_write_text(pigmint_content, content_css)

        user_chrome = chrome_dir / "userChrome.css"
        user_content = chrome_dir / "userContent.css"
        upsert_marked_block(user_chrome, '@import url("pigmint-chrome.css");', prepend=True)
        upsert_marked_block(user_content, '@import url("pigmint-content.css");', prepend=True)

        written.extend(
            [
                str(user_js),
                str(pigmint_chrome),
                str(pigmint_content),
                str(user_chrome),
                str(user_content),
            ]
        )

    return TargetResult(
        name="firefox",
        status="applied",
        message=f"Themed {len(profiles)} Firefox profile(s)",
        files_written=written,
    )


def cleanup_firefox(home: Path) -> List[str]:
    """Remove Pigmint marker blocks and stylesheets from all Firefox profiles."""
    cleaned: List[str] = []
    for prof in _discover_firefox_profiles(home):
        if remove_marked_block(prof / "user.js", start_marker=_JS_START, end_marker=_JS_END):
            cleaned.append(str(prof / "user.js"))
        chrome_dir = prof / "chrome"
        if remove_marked_block(chrome_dir / "userChrome.css"):
            cleaned.append(str(chrome_dir / "userChrome.css"))
        if remove_marked_block(chrome_dir / "userContent.css"):
            cleaned.append(str(chrome_dir / "userContent.css"))
        for fname in ("pigmint-chrome.css", "pigmint-content.css"):
            fpath = chrome_dir / fname
            if fpath.is_file() and not fpath.is_symlink():
                fpath.unlink()
                cleaned.append(str(fpath))
    return cleaned


def _build_chromium_manifest(ctx: TargetContext) -> Dict[str, object]:
    p = ctx.palette
    return {
        "manifest_version": 3,
        "name": "Pigmint Dynamic Theme",
        "version": "1.0",
        "description": f"Wallpaper-derived browser theme ({p.mode}, accent {p.accent})",
        "theme": {
            "colors": {
                "frame": list(hex_to_rgb(p.header_bg)),
                "frame_inactive": list(hex_to_rgb(p.panel_bg)),
                "toolbar": list(hex_to_rgb(p.background)),
                "tab_text": list(hex_to_rgb(p.foreground)),
                "tab_background_text": list(hex_to_rgb(p.dark_foreground)),
                "bookmark_text": list(hex_to_rgb(p.foreground)),
                "ntp_background": list(hex_to_rgb(p.background)),
                "ntp_text": list(hex_to_rgb(p.foreground)),
                "omnibox_background": list(hex_to_rgb(p.view_bg)),
                "omnibox_text": list(hex_to_rgb(p.foreground)),
                "button_background": list(hex_to_rgb(p.card_bg)),
            }
        },
    }


def _get_managed_policy_dirs() -> List[Path]:
    env_dirs = os.environ.get("PIGMINT_CHROMIUM_POLICY_DIRS", "").strip()
    if env_dirs:
        return [Path(d.strip()) for d in re.split(r"[:\n]", env_dirs) if d.strip()]
    return list(_MANAGED_POLICY_DIRS)


def _chromium_policy_color(palette: Palette) -> str:
    """Derive a calibrated BrowserThemeColor that harmonizes with Cinnamon, T3 Code & Antigravity.

    Empirically verified on Chromium 130+: BrowserThemeColor amplifies HSL saturation when
    generating the dark toolbar. Keeping dark-mode seed lightness around L≈0.23–0.25 with
    calm OKLab chroma (C ≤ 0.020) keeps HSL saturation modest (~18%) so Helium/Chromium
    renders a refined, atmospheric dark toolbar instead of a neon/bright slab.
    In light mode, targeting L≈0.92–0.96 with C ≤ 0.022 produces crisp tinted light chrome.
    """
    if palette.mode == "dark":
        L, C, H = rgb_to_oklch(hex_to_rgb(palette.background))
        L = max(0.205, min(0.275, L))
        # Keep true monochrome wallpapers neutral graphite; calm chroma on colored wallpapers so
        # Chromium's HSL toolbar lift stays refined instead of oversaturating.
        if C < 0.006 or palette.surface_tint <= 0.05:
            C = min(0.004, C)
        else:
            C = min(0.020, max(0.008, C * 0.58))
        return rgb_to_hex(oklch_to_rgb((L, C, H)))

    L, C, H = rgb_to_oklch(hex_to_rgb(palette.header_bg))
    L = max(0.92, min(0.96, L))
    C = min(0.020, C) if C >= 0.006 else min(0.004, C)
    return rgb_to_hex(oklch_to_rgb((L, C, H)))


def _write_managed_policies(ctx: TargetContext, policy_json: str, policy_color: Optional[str] = None) -> List[str]:
    """Write Chromium/Helium/Chrome/Brave/Edge policy JSON if dir is writable or helper has passwordless sudo."""
    updated: List[str] = []
    existing_dirs = [d for d in _get_managed_policy_dirs() if d.is_dir() and not d.is_symlink()]

    all_writable = True
    for pdir in existing_dirs:
        target = pdir / "pigmint-color.json"
        if os.access(pdir, os.W_OK):
            atomic_write_text(target, policy_json, mode=0o644)
            updated.append(str(target))
        else:
            all_writable = False

    if not existing_dirs or not all_writable:
        helper = Path("/usr/local/bin/pigmint-browser-policy")
        if helper.is_file() and shutil.which("sudo"):
            color_hex = (policy_color or _chromium_policy_color(ctx.palette)).lstrip("#").lower()
            scheme = ctx.palette.mode
            try:
                check = subprocess.run(
                    ["sudo", "-n", "-l", str(helper), color_hex, scheme],
                    capture_output=True,
                    text=True,
                    timeout=3,
                    check=False,
                )
                if check.returncode == 0:
                    res = subprocess.run(
                        ["sudo", "-n", str(helper), color_hex, scheme],
                        capture_output=True,
                        text=True,
                        timeout=5,
                        check=False,
                    )
                    if res.returncode == 0:
                        for pdir in _get_managed_policy_dirs():
                            target = pdir / "pigmint-color.json"
                            if pdir.is_dir() and not pdir.is_symlink() and target.is_file():
                                if str(target) not in updated:
                                    updated.append(str(target))
            except (OSError, subprocess.SubprocessError):
                pass
    return updated


def _clear_managed_policies() -> List[str]:
    """Remove pigmint-color.json from managed policy directories on reset."""
    removed: List[str] = []
    existing_dirs = [d for d in _get_managed_policy_dirs() if d.is_dir() and not d.is_symlink()]
    helper_targets: List[Path] = []
    for pdir in existing_dirs:
        target = pdir / "pigmint-color.json"
        if not target.exists():
            continue
        if os.access(pdir, os.W_OK):
            target.unlink(missing_ok=True)
            removed.append(str(target))
        else:
            helper_targets.append(target)

    if helper_targets:
        helper = Path("/usr/local/bin/pigmint-browser-policy")
        if helper.is_file() and shutil.which("sudo"):
            try:
                res = subprocess.run(
                    ["sudo", "-n", str(helper), "--clear"],
                    capture_output=True,
                    text=True,
                    timeout=5,
                    check=False,
                )
                if res.returncode == 0:
                    for target in helper_targets:
                        if str(target) not in removed:
                            removed.append(str(target))
            except (OSError, subprocess.SubprocessError):
                pass
    return removed


def _chromium_data_roots(paths: PigmintPaths) -> List[Tuple[str, Path]]:
    """Return (browser_label, user_data_dir) pairs for Helium, Chromium, Chrome, and Brave."""
    xdg_config = paths.config_dir.parent
    roots: List[Tuple[str, Path]] = []
    helium_env = os.environ.get("HELIUM_CONFIG_HOME", "").strip()
    if helium_env:
        roots.append(("Helium", Path(helium_env).expanduser() / "net.imput.helium"))
    roots.extend(
        [
            ("Helium", xdg_config / "net.imput.helium"),
            ("Helium", xdg_config / "net.imput.helium.dev"),
            ("Helium", xdg_config / "helium"),
            ("Helium", paths.home / ".var" / "app" / "net.imput.helium" / "config" / "net.imput.helium"),
            ("Chromium", xdg_config / "chromium"),
            ("Chrome", xdg_config / "google-chrome"),
            ("Brave", xdg_config / "BraveSoftware" / "Brave-Browser"),
        ]
    )
    return roots


def _is_singleton_lock_alive(lock_file: Path) -> bool:
    """Return True if Chromium/Helium SingletonLock is present and belongs to a live or unknown process."""
    if not (lock_file.exists() or lock_file.is_symlink()):
        return False
    if not lock_file.is_symlink():
        return True
    try:
        target = os.readlink(lock_file)
    except OSError:
        return True
    # Linux Chromium SingletonLock target format is "<hostname>-<pid>"
    if "-" not in target:
        return True
    host_part, pid_part = target.rsplit("-", 1)
    if host_part != socket.gethostname():
        # Different host or synthetic test lock: treat conservatively as locked
        return True
    if not pid_part.isdigit():
        return True
    pid = int(pid_part)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


_FALLBACK_BROWSER_BINARIES = {
    "Helium": ("helium", "helium-browser"),
    "Chromium": ("chromium", "chromium-browser"),
    "Chrome": ("google-chrome", "google-chrome-stable"),
    "Brave": ("brave-browser", "brave"),
}


def _singleton_lock_pid(lock_file: Path) -> Optional[int]:
    """Return the PID from a local Chromium SingletonLock symlink target, if valid."""
    if not lock_file.is_symlink():
        return None
    try:
        target = os.readlink(lock_file)
    except OSError:
        return None
    if "-" not in target:
        return None
    host_part, pid_part = target.rsplit("-", 1)
    if host_part != socket.gethostname() or not pid_part.isdigit():
        return None
    return int(pid_part)


def _resolve_running_browser_cmd(label: str, data_root: Path, lock_file: Path) -> Optional[List[str]]:
    """Resolve the exact executable for a running Chromium-family browser without spawning anything."""
    pid = _singleton_lock_pid(lock_file)
    if pid is None:
        # Foreign/stale/unknown lock: never guess an executable and spawn a stray browser.
        return None

    if label == "Helium" and ".var" in data_root.parts and "net.imput.helium" in data_root.parts:
        if shutil.which("flatpak"):
            return ["flatpak", "run", "net.imput.helium"]
        return None

    # Helium AppImage: use the original AppImage path recorded in the process environment.
    try:
        env_raw = Path(f"/proc/{pid}/environ").read_bytes()
    except OSError:
        env_raw = b""
    for entry in env_raw.split(b"\0"):
        if entry.startswith(b"APPIMAGE="):
            appimage = entry.split(b"=", 1)[1].decode("utf-8", errors="surrogateescape").strip()
            if appimage and os.path.isfile(appimage) and os.access(appimage, os.X_OK):
                return [appimage]
            break

    # Native binary: resolve /proc/<pid>/exe if it still exists and is executable.
    try:
        exe = os.readlink(f"/proc/{pid}/exe")
    except OSError:
        exe = ""
    if exe and not exe.endswith(" (deleted)"):
        exe_path = Path(exe)
        if exe_path.is_file() and os.access(exe_path, os.X_OK):
            return [str(exe_path)]

    for binary in _FALLBACK_BROWSER_BINARIES.get(label, ()):
        found = shutil.which(binary)
        if found:
            return [found]
    return None


def _refresh_running_chromium_policies(paths: PigmintPaths) -> List[str]:
    """Ask already-running Chromium-family browsers to reload managed policies live."""
    refreshed: List[str] = []
    seen_cmds: set[Tuple[str, ...]] = set()
    for label, data_root in _chromium_data_roots(paths):
        lock_file = data_root / "SingletonLock"
        if not _is_singleton_lock_alive(lock_file):
            continue
        cmd = _resolve_running_browser_cmd(label, data_root, lock_file)
        if not cmd:
            continue
        is_flatpak = cmd[0] == "flatpak"
        full_cmd = [*cmd]
        if not is_flatpak:
            full_cmd.append(f"--user-data-dir={data_root}")
        full_cmd.extend(["--refresh-platform-policy", "--no-startup-window"])
        key = tuple(full_cmd)
        if key in seen_cmds:
            continue
        seen_cmds.add(key)
        try:
            proc = subprocess.run(
                full_cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        if proc.returncode == 0:
            refreshed.append(str(data_root))
    return refreshed


def _iter_chromium_pref_files(paths: PigmintPaths, skip_locked: bool = True) -> List[Tuple[str, Path]]:
    """Yield (browser_label, Preferences_path) for Helium/Chromium/Chrome/Brave profiles."""
    found: List[Tuple[str, Path]] = []
    seen: set[Path] = set()
    for label, data_root in _chromium_data_roots(paths):
        if not data_root.is_dir():
            continue
        if skip_locked and _is_singleton_lock_alive(data_root / "SingletonLock"):
            continue
        profile_dirs = [data_root / "Default"] + sorted(data_root.glob("Profile *"))
        for prof_dir in profile_dirs:
            pref_path = prof_dir / "Preferences"
            if not pref_path.is_file():
                continue
            resolved = pref_path.resolve()
            if resolved in seen:
                continue
            seen.add(resolved)
            found.append((label, pref_path))
    return found


def snapshot_chromium_preferences(paths: PigmintPaths) -> Dict[str, Dict[str, Any]]:
    """Capture original Helium/Chromium theme keys per profile before first apply."""
    snap: Dict[str, Dict[str, Any]] = {}
    for _, pref_path in _iter_chromium_pref_files(paths, skip_locked=False):
        try:
            data = json.loads(pref_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        if not isinstance(data, dict):
            continue
        browser = data.get("browser")
        theme = browser.get("theme") if isinstance(browser, dict) else None
        entry: Dict[str, Any] = {}
        for key in _THEME_PREF_KEYS:
            if isinstance(theme, dict) and key in theme:
                entry[key] = theme[key]
            else:
                entry[key] = None
        snap[str(pref_path)] = entry
    return snap


def _update_user_chromium_preferences(ctx: TargetContext) -> Tuple[List[str], List[str]]:
    """Update user-space Helium/Chromium/Chrome Preferences color keys atomically when unlocked."""
    updated: List[str] = []
    updated_labels: List[str] = []
    signed_argb = rgb_to_argb_signed32(hex_to_rgb(ctx.palette.accent))
    color_variant = 2  # Neutral (subtle tinted dark/light chrome with accent highlights)
    color_scheme = 2 if ctx.palette.mode == "dark" else 1  # Dark vs Light

    for label, pref_path in _iter_chromium_pref_files(ctx.paths, skip_locked=True):
        try:
            data = json.loads(pref_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        if not isinstance(data, dict):
            continue
        browser = data.setdefault("browser", {})
        if not isinstance(browser, dict):
            continue
        theme = browser.setdefault("theme", {})
        if not isinstance(theme, dict):
            continue
        theme["user_color2"] = signed_argb
        theme["color_variant2"] = color_variant
        theme["color_scheme2"] = color_scheme
        atomic_write_text(pref_path, json.dumps(data, separators=(",", ":")))
        updated.append(str(pref_path))
        if label not in updated_labels:
            updated_labels.append(label)
    return updated, updated_labels


def apply_chromium(ctx: TargetContext) -> TargetResult:
    """Generate Helium/Chromium managed policy, unpacked theme extension, and user prefs fallback."""
    if ctx.dry_run:
        return TargetResult(name="chromium", status="applied", message="Would write Helium/Chromium policy & theme")

    written: List[str] = []
    policy_color = _chromium_policy_color(ctx.palette)
    policy_obj = {
        "BrowserThemeColor": policy_color,
        "BrowserColorScheme": ctx.palette.mode,
    }
    policy_json = json.dumps(policy_obj, indent=2) + "\n"

    state_policy = ctx.paths.current_dir / "chromium-policy.json"
    atomic_write_text(state_policy, policy_json)
    written.append(str(state_policy))

    ext_dir = ctx.paths.data_dir / "chromium-theme"
    manifest_path = ext_dir / "manifest.json"
    atomic_write_text(manifest_path, json.dumps(_build_chromium_manifest(ctx), indent=2) + "\n")
    written.append(str(manifest_path))

    policy_written = _write_managed_policies(ctx, policy_json, policy_color=policy_color)
    written.extend(policy_written)

    refreshed: List[str] = []
    if policy_written:
        refreshed = _refresh_running_chromium_policies(ctx.paths)

    pref_written, pref_labels = _update_user_chromium_preferences(ctx)
    written.extend(pref_written)

    notes = ["unpacked theme ready"]
    if policy_written:
        notes.append(f"{len(policy_written)} managed policy")
        if refreshed:
            notes.append("live policy reload")
    if pref_written:
        label_str = "/".join(pref_labels)
        notes.append(f"{len(pref_written)} {label_str} Preferences")
    if not policy_written and any(
        label == "Helium" and _is_singleton_lock_alive(data_root / "SingletonLock")
        for label, data_root in _chromium_data_roots(ctx.paths)
    ):
        notes.append("Helium running (run ./install.sh to enable live policy reload)")

    return TargetResult(
        name="chromium",
        status="applied",
        message="; ".join(notes),
        files_written=written,
    )


def cleanup_chromium(
    paths: PigmintPaths,
    backup_prefs: Optional[Dict[str, Dict[str, Any]]] = None,
    locked_out: Optional[List[str]] = None,
) -> List[str]:
    """Restore Helium/Chromium Preferences, remove unpacked theme, and clear managed policies."""
    cleaned: List[str] = []
    policy_removed = _clear_managed_policies()
    cleaned.extend(policy_removed)
    if policy_removed:
        _refresh_running_chromium_policies(paths)

    ext_dir = paths.data_dir / "chromium-theme"
    if ext_dir.is_dir() and not ext_dir.is_symlink():
        shutil.rmtree(ext_dir, ignore_errors=True)
        cleaned.append(str(ext_dir))

    backup = backup_prefs or {}
    unlocked_paths = {p for _, p in _iter_chromium_pref_files(paths, skip_locked=True)}
    if locked_out is not None:
        for label, pref_path in _iter_chromium_pref_files(paths, skip_locked=False):
            if pref_path in unlocked_paths:
                continue
            try:
                data = json.loads(pref_path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                continue
            browser = data.get("browser") if isinstance(data, dict) else None
            theme = browser.get("theme") if isinstance(browser, dict) else None
            if isinstance(theme, dict) and any(k in theme for k in _THEME_PREF_KEYS):
                locked_out.append(f"{label} Preferences locked ({pref_path.parent.name})")

    for _, pref_path in _iter_chromium_pref_files(paths, skip_locked=True):
        key_str = str(pref_path)
        try:
            data = json.loads(pref_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue
        if not isinstance(data, dict):
            continue
        browser = data.get("browser")
        theme = browser.get("theme") if isinstance(browser, dict) else None
        if not isinstance(theme, dict):
            continue

        orig = backup.get(key_str)
        changed = False
        for k in _THEME_PREF_KEYS:
            if orig is not None:
                if orig.get(k) is None:
                    if k in theme:
                        theme.pop(k, None)
                        changed = True
                elif theme.get(k) != orig[k]:
                    theme[k] = orig[k]
                    changed = True
            elif k in theme:
                theme.pop(k, None)
                changed = True

        if changed:
            atomic_write_text(pref_path, json.dumps(data, separators=(",", ":")))
            cleaned.append(key_str)
    return cleaned
