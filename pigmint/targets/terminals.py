"""Terminal theming target: GNOME Terminal (dconf), live PTY OSC broadcast, and modern terminals."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import List, Optional, Tuple

from pigmint.gsettings import SettingsBackend
from pigmint.palette import Palette
from pigmint.targets.base import (
    TargetContext,
    TargetResult,
    atomic_write_text,
    remove_marked_block,
    upsert_marked_block,
)
from pigmint.templates import render_named_template

_GHOSTTY_START = "# >>> PIGMINT START >>>"
_GHOSTTY_END = "# <<< PIGMINT END <<<"

_DEFAULT_GNOME_TERM_UUID = "b1dcc9dd-5262-4d8d-a863-c897e6d979b9"
_UUID_RE = re.compile(r"[0-9a-fA-F-]{36}")


def build_osc_sequences(palette: Palette) -> str:
    """Build standard xterm OSC escape sequences for live PTY retinting."""
    chunks = [
        f"\033]10;{palette.foreground}\007",
        f"\033]11;{palette.background}\007",
        f"\033]12;{palette.cursor}\007",
        f"\033]17;{palette.selection_background}\007",
        f"\033]19;{palette.selection_foreground}\007",
    ]
    for idx in range(16):
        chunks.append(f"\033]4;{idx};{getattr(palette, f'color{idx}')}\007")
    return "".join(chunks)


def broadcast_osc_to_ptys(palette: Palette, pts_dir: Path = Path("/dev/pts")) -> int:
    """Write OSC sequences non-blockingly to user-owned PTYs. Returns count updated."""
    if not pts_dir.is_dir():
        return 0
    payload = build_osc_sequences(palette).encode("utf-8")
    uid = os.getuid()
    count = 0
    for entry in pts_dir.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            st = entry.stat()
            if st.st_uid != uid:
                continue
            fd = os.open(str(entry), os.O_WRONLY | os.O_NONBLOCK)
            try:
                os.write(fd, payload)
                count += 1
            finally:
                os.close(fd)
        except OSError:
            continue
    return count


def _gnome_terminal_profile_list_raw(gsettings: SettingsBackend) -> str:
    raw = gsettings.get("org.gnome.Terminal.ProfilesList", "list")
    if not raw:
        raw = gsettings.dconf_read("/org/gnome/terminal/legacy/profiles:/list")
    return raw or "[]"


def _gnome_terminal_default_uuid(gsettings: SettingsBackend) -> str:
    raw = gsettings.get("org.gnome.Terminal.ProfilesList", "default")
    if not raw:
        raw = gsettings.dconf_read("/org/gnome/terminal/legacy/profiles:/default")
    return (raw or "").strip().strip("'\"")


def resolve_gnome_terminal_target_uuid(gsettings: SettingsBackend) -> Optional[str]:
    """Return the exact GNOME Terminal profile UUID Pigmint will modify."""
    if not gsettings.has_schema("org.gnome.Terminal.ProfilesList"):
        return None
    uuids = _UUID_RE.findall(_gnome_terminal_profile_list_raw(gsettings))
    if not uuids:
        return _DEFAULT_GNOME_TERM_UUID
    default_uuid = _gnome_terminal_default_uuid(gsettings)
    if default_uuid and default_uuid in uuids:
        return default_uuid
    return uuids[0]


def _configure_gnome_terminal(ctx: TargetContext) -> str:
    """Apply palette to GNOME Terminal's default profile via dconf/gsettings."""
    g = ctx.gsettings
    schema = "org.gnome.Terminal.ProfilesList"
    if not g.has_schema(schema):
        return "gnome-terminal schema absent"

    uuids = _UUID_RE.findall(_gnome_terminal_profile_list_raw(g))
    default_uuid = _gnome_terminal_default_uuid(g)
    target_uuid = resolve_gnome_terminal_target_uuid(g)
    assert target_uuid is not None

    created_new = False
    if not uuids:
        created_new = True
        g.dconf_write("/org/gnome/terminal/legacy/profiles:/list", f"['{target_uuid}']")
        g.dconf_write("/org/gnome/terminal/legacy/profiles:/default", f"'{target_uuid}'")
    elif default_uuid != target_uuid:
        g.dconf_write("/org/gnome/terminal/legacy/profiles:/default", f"'{target_uuid}'")

    p = ctx.palette
    base = f"/org/gnome/terminal/legacy/profiles:/:{target_uuid}/"
    pal_list = ", ".join(f"'{getattr(p, f'color{i}')}'" for i in range(16))

    # Only name the profile if Pigmint created it; never rename the user's existing profile
    if created_new:
        g.dconf_write(f"{base}visible-name", "'Pigmint'")
    g.dconf_write(f"{base}use-theme-colors", "false")
    g.dconf_write(f"{base}background-color", f"'{p.background}'")
    g.dconf_write(f"{base}foreground-color", f"'{p.foreground}'")
    g.dconf_write(f"{base}cursor-colors-set", "true")
    g.dconf_write(f"{base}cursor-background-color", f"'{p.cursor}'")
    g.dconf_write(f"{base}cursor-foreground-color", f"'{p.background}'")
    g.dconf_write(f"{base}highlight-colors-set", "true")
    g.dconf_write(f"{base}highlight-background-color", f"'{p.selection_background}'")
    g.dconf_write(f"{base}highlight-foreground-color", f"'{p.selection_foreground}'")
    g.dconf_write(f"{base}palette", f"[{pal_list}]")
    return f"gnome-terminal:{target_uuid}"


def apply_terminals(ctx: TargetContext) -> TargetResult:
    """Apply Pigmint palette to GNOME Terminal, live PTYs, and external terminal configs."""
    if ctx.dry_run:
        return TargetResult(name="terminals", status="applied", message="Would update GNOME Terminal, PTYs, and configs")

    written: List[str] = []
    xdg_config = ctx.paths.config_dir.parent

    # 1. GNOME Terminal
    gt_status = _configure_gnome_terminal(ctx)

    # 2. Live PTY broadcast + reusable osc.sh helper
    osc_payload = build_osc_sequences(ctx.palette)
    osc_script = ctx.paths.current_dir / "osc.sh"
    osc_script.parent.mkdir(parents=True, exist_ok=True)
    escaped = "".join(
        f"\\033]{code};{val}\\007"
        for code, val in [
            ("10", ctx.palette.foreground),
            ("11", ctx.palette.background),
            ("12", ctx.palette.cursor),
            *[(f"4;{i}", getattr(ctx.palette, f"color{i}")) for i in range(16)],
        ]
    )
    osc_script.write_text(f"#!/bin/sh\nprintf '{escaped}'\n", encoding="utf-8")
    osc_script.chmod(0o755)
    written.append(str(osc_script))

    # Live PTY broadcast is opt-in (default False) to avoid injecting OSC into SSH/tmux/IDE PTYs;
    # Ghostty reloads live via SIGUSR2 and GNOME Terminal reloads live via dconf.
    pty_count = broadcast_osc_to_ptys(ctx.palette) if (ctx.config.osc_broadcast and osc_payload) else 0

    # 3. Render modern terminal themes into current_dir and into active app configs
    term_specs = [
        ("kitty", "kitty.conf.tpl", "kitty.conf", xdg_config / "kitty" / "pigmint.conf"),
        ("alacritty", "alacritty.toml.tpl", "alacritty.toml", xdg_config / "alacritty" / "pigmint.toml"),
        ("ghostty", "ghostty.conf.tpl", "ghostty.conf", xdg_config / "ghostty" / "themes" / "pigmint"),
        ("tilix", "tilix.json.tpl", "tilix.json", xdg_config / "tilix" / "schemes" / "pigmint.json"),
        ("wezterm", "wezterm.toml.tpl", "wezterm.toml", xdg_config / "wezterm" / "colors" / "pigmint.toml"),
    ]
    ghostty_updated = False
    for binary, tpl_name, state_name, app_dest in term_specs:
        rendered = render_named_template(tpl_name, ctx.palette, user_templates_dir=ctx.paths.user_templates_dir)
        state_file = ctx.paths.current_dir / state_name
        atomic_write_text(state_file, rendered)
        written.append(str(state_file))

        if binary == "ghostty":
            native_dir = xdg_config / "ghostty"
            flatpak_root = ctx.paths.home / ".var" / "app" / "com.mitchellh.ghostty"
            flatpak_ghostty = flatpak_root / "config" / "ghostty"
            ghostty_dirs: List[Tuple[Path, bool]] = [
                (native_dir, bool(shutil.which("ghostty") or native_dir.exists()))
            ]
            if flatpak_root.is_dir():
                ghostty_dirs.append((flatpak_ghostty, True))
            for gdir, enabled in ghostty_dirs:
                if not enabled:
                    continue
                theme_dest = gdir / "themes" / "pigmint"
                atomic_write_text(theme_dest, rendered)
                written.append(str(theme_dest))

                # Wire whichever Ghostty config file(s) exist (or default to `config`)
                cfg_targets = [p for p in (gdir / "config.ghostty", gdir / "config") if p.is_file()]
                if not cfg_targets:
                    cfg_targets = [gdir / "config"]
                for cfg_main in cfg_targets:
                    upsert_marked_block(
                        cfg_main,
                        "theme = pigmint",
                        start_marker=_GHOSTTY_START,
                        end_marker=_GHOSTTY_END,
                    )
                    written.append(str(cfg_main))
                ghostty_updated = True
        elif shutil.which(binary) or app_dest.parent.exists():
            atomic_write_text(app_dest, rendered)
            written.append(str(app_dest))

    if ghostty_updated:
        _reload_running_ghostty()

    notes = [gt_status]
    if pty_count:
        notes.append(f"{pty_count} PTY(s) updated")
    if ghostty_updated:
        notes.append("Ghostty themed")

    return TargetResult(
        name="terminals",
        status="applied",
        message="; ".join(notes),
        files_written=written,
    )


def _reload_running_ghostty() -> None:
    pkill = shutil.which("pkill")
    if not pkill:
        return
    subprocess.run([pkill, "-USR2", "-u", str(os.getuid()), "-x", "ghostty"], capture_output=True, check=False)


def cleanup_ghostty(xdg_config: Path, home: Path | None = None) -> List[str]:
    """Remove Pigmint's marked theme directive from Ghostty config, delete theme file, and reload Ghostty."""
    cleaned: List[str] = []
    ghostty_dirs = [xdg_config / "ghostty"]
    if home is not None:
        flatpak_root = home / ".var" / "app" / "com.mitchellh.ghostty"
        fp = flatpak_root / "config" / "ghostty"
        if flatpak_root.is_dir() or fp.is_dir():
            ghostty_dirs.append(fp)
    for ghostty_dir in ghostty_dirs:
        for cfg_name in ("config.ghostty", "config"):
            cfg_path = ghostty_dir / cfg_name
            if remove_marked_block(cfg_path, start_marker=_GHOSTTY_START, end_marker=_GHOSTTY_END):
                cleaned.append(str(cfg_path))
        theme_file = ghostty_dir / "themes" / "pigmint"
        if theme_file.is_file():
            theme_file.unlink()
            cleaned.append(str(theme_file))
    if cleaned:
        _reload_running_ghostty()
    return cleaned
