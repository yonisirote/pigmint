"""Terminal theming target: GNOME Terminal (dconf), live PTY OSC broadcast, and modern terminals."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import List, Optional, Tuple

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10 (Linux Mint 21)
    import tomli as tomllib  # type: ignore[no-redef]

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

_MARKER_START = "# >>> PIGMINT START >>>"
_MARKER_END = "# <<< PIGMINT END <<<"
_GHOSTTY_START = _MARKER_START
_GHOSTTY_END = _MARKER_END

_DEFAULT_GNOME_TERM_UUID = "b1dcc9dd-5262-4d8d-a863-c897e6d979b9"
_UUID_RE = re.compile(r"[0-9a-fA-F-]{36}")
_TOML_SECTION_RE = re.compile(r"^\[[^\]]+\]", re.MULTILINE)
_TOML_GENERAL_RE = re.compile(r"^\[general\][ \t]*(?:#.*)?$", re.MULTILINE)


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

    # Batch all profile keys in a single `dconf load` call instead of 10-11 subprocesses.
    # Only name the profile if Pigmint created it; never rename the user's existing profile.
    dconf_lines = ["[/]"]
    if created_new:
        dconf_lines.append("visible-name='Pigmint'")
    dconf_lines.extend(
        [
            "use-theme-colors=false",
            f"background-color='{p.background}'",
            f"foreground-color='{p.foreground}'",
            "cursor-colors-set=true",
            f"cursor-background-color='{p.cursor}'",
            f"cursor-foreground-color='{p.background}'",
            "highlight-colors-set=true",
            f"highlight-background-color='{p.selection_background}'",
            f"highlight-foreground-color='{p.selection_foreground}'",
            f"palette=[{pal_list}]",
        ]
    )
    ok = g.dconf_load(base, "\n".join(dconf_lines) + "\n")
    if not ok:
        return f"gnome-terminal:{target_uuid} (dconf failed)"
    return f"gnome-terminal:{target_uuid}"


def _alacritty_import_value(app_dest: Path, home: Optional[Path]) -> str:
    if home is not None and app_dest == home / ".config" / "alacritty" / "pigmint.toml":
        return "~/.config/alacritty/pigmint.toml"
    return app_dest.as_posix()


def _parse_toml_dict(text: str) -> Optional[dict]:
    try:
        parsed = tomllib.loads(text)
        return parsed if isinstance(parsed, dict) else None
    except (tomllib.TOMLDecodeError, ValueError):
        return None


def _find_general_section_span(text: str) -> Optional[Tuple[int, int, int]]:
    """Return (header_start, header_end, section_end) for `[general]`, or None."""
    match = _TOML_GENERAL_RE.search(text)
    if not match:
        return None
    header_start = match.start()
    nl = text.find("\n", match.end())
    header_end = len(text) if nl == -1 else nl + 1
    next_sec = _TOML_SECTION_RE.search(text, header_end)
    section_end = next_sec.start() if next_sec else len(text)
    return header_start, header_end, section_end


def _wire_alacritty_import(cfg_path: Path, import_value: str) -> bool:
    """Safely wire `import_value` into Alacritty's `[general].import` without breaking TOML."""
    if not cfg_path.is_file():
        return False
    raw = cfg_path.read_text(encoding="utf-8")
    parsed = _parse_toml_dict(raw)
    if parsed is None:
        return False

    general = parsed.get("general")
    if isinstance(general, dict):
        imports = general.get("import")
        if isinstance(imports, list) and import_value in imports:
            return False

    span = _find_general_section_span(raw)
    if span is None:
        # No [general] table exists: safe to append a marked block.
        candidate_block = f'[general]\nimport = ["{import_value}"]'
        sep = "\n" if raw and not raw.endswith("\n") else ""
        preview = f"{raw}{sep}{_MARKER_START}\n{candidate_block}\n{_MARKER_END}\n"
        if _parse_toml_dict(preview) is None:
            return False
        upsert_marked_block(
            cfg_path,
            candidate_block,
            start_marker=_MARKER_START,
            end_marker=_MARKER_END,
        )
        return True

    _, header_end, section_end = span
    body = raw[header_end:section_end]
    import_match = re.search(
        r"^([ \t]*import[ \t]*=[ \t]*\[)(.*?)(\])",
        body,
        flags=re.MULTILINE | re.DOTALL,
    )
    if import_match:
        inner = import_match.group(2)
        entry = f'"{import_value}"'
        if inner.strip() == "":
            new_inner = entry
        elif inner.rstrip().endswith(","):
            new_inner = f"{inner.rstrip()} {entry}"
        elif "\n" in inner:
            lines = inner.rstrip().splitlines()
            last = lines[-1] if lines else ""
            leading_ws = re.match(r"^[ \t]*", last)
            indent = leading_ws.group(0) if leading_ws else ""
            # Insert comma before any trailing inline `# comment` on the last entry line
            in_str = False
            esc = False
            comment_pos = -1
            for idx_c, ch in enumerate(last):
                if in_str:
                    if esc:
                        esc = False
                    elif ch == "\\":
                        esc = True
                    elif ch == '"':
                        in_str = False
                elif ch == '"':
                    in_str = True
                elif ch == "#":
                    comment_pos = idx_c
                    break
            if comment_pos != -1:
                before_comment = last[:comment_pos].rstrip()
                comment_tail = last[comment_pos:]
                sep_comma = "" if before_comment.endswith(",") else ","
                lines[-1] = f"{before_comment}{sep_comma} {comment_tail}"
                prefix_block = "\n".join(lines)
                new_inner = f"{prefix_block}\n{indent}{entry}\n"
            else:
                sep_comma = "" if last.rstrip().endswith(",") else ","
                new_inner = f"{inner.rstrip()}{sep_comma}\n{indent}{entry}\n"
        else:
            new_inner = f"{inner.rstrip()}, {entry}"
        updated_body = (
            body[: import_match.start(2)]
            + new_inner
            + body[import_match.end(2) :]
        )
        updated = raw[:header_end] + updated_body + raw[section_end:]
    else:
        entry_line = f'import = ["{import_value}"]\n'
        prefix = "" if (header_end == len(raw) or raw[:header_end].endswith("\n")) else "\n"
        updated = raw[:header_end] + prefix + entry_line + raw[header_end:]

    if _parse_toml_dict(updated) is None:
        return False
    atomic_write_text(cfg_path, updated)
    return True


def _unwire_alacritty_import(cfg_path: Path, import_values: Tuple[str, ...]) -> bool:
    """Remove Pigmint's import entry from `alacritty.toml` cleanly without breaking TOML."""
    if not cfg_path.is_file():
        return False
    if remove_marked_block(cfg_path, start_marker=_MARKER_START, end_marker=_MARKER_END):
        return True

    raw = cfg_path.read_text(encoding="utf-8")
    parsed = _parse_toml_dict(raw)
    if parsed is None:
        return False
    general = parsed.get("general")
    if not isinstance(general, dict):
        return False
    imports = general.get("import")
    if not isinstance(imports, list):
        return False
    matched_vals = [v for v in imports if isinstance(v, str) and v in import_values]
    if not matched_vals:
        return False

    span = _find_general_section_span(raw)
    if span is None:
        return False
    _, header_end, section_end = span
    body = raw[header_end:section_end]
    import_match = re.search(
        r"^([ \t]*import[ \t]*=[ \t]*\[)(.*?)(\][ \t]*(?:#.*)?\r?\n?)",
        body,
        flags=re.MULTILINE | re.DOTALL,
    )
    if not import_match:
        return False

    remaining = [v for v in imports if v not in matched_vals]
    if not remaining:
        updated_body = body[: import_match.start()] + body[import_match.end() :]
    else:
        rendered_items = ", ".join(f'"{v}"' for v in remaining)
        updated_body = (
            body[: import_match.start(2)]
            + rendered_items
            + body[import_match.end(2) :]
        )
    updated = raw[:header_end] + updated_body + raw[section_end:]
    if _parse_toml_dict(updated) is None:
        return False
    atomic_write_text(cfg_path, updated)
    return True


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
            ("17", ctx.palette.selection_background),
            ("19", ctx.palette.selection_foreground),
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
    kitty_updated = False
    alacritty_updated = False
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
        elif binary == "kitty":
            if shutil.which("kitty") or (xdg_config / "kitty").exists():
                atomic_write_text(app_dest, rendered)
                written.append(str(app_dest))
                kitty_cfg = xdg_config / "kitty" / "kitty.conf"
                if kitty_cfg.is_file() or (xdg_config / "kitty").is_dir():
                    upsert_marked_block(
                        kitty_cfg,
                        "include pigmint.conf",
                        start_marker=_MARKER_START,
                        end_marker=_MARKER_END,
                    )
                    written.append(str(kitty_cfg))
                kitty_updated = True
        elif binary == "alacritty":
            alacritty_cfg = xdg_config / "alacritty" / "alacritty.toml"
            if shutil.which("alacritty") or app_dest.parent.exists():
                atomic_write_text(app_dest, rendered)
                written.append(str(app_dest))
                if alacritty_cfg.is_file():
                    import_val = _alacritty_import_value(app_dest, ctx.paths.home)
                    if _wire_alacritty_import(alacritty_cfg, import_val):
                        written.append(str(alacritty_cfg))
                        alacritty_updated = True
                else:
                    alacritty_updated = True
        elif shutil.which(binary) or app_dest.parent.exists():
            atomic_write_text(app_dest, rendered)
            written.append(str(app_dest))

    if ghostty_updated:
        _reload_running_ghostty()
    if kitty_updated:
        _reload_running_kitty()

    notes = [gt_status]
    if pty_count:
        notes.append(f"{pty_count} PTY(s) updated")
    if ghostty_updated:
        notes.append("Ghostty themed")
    if kitty_updated:
        notes.append("Kitty themed")
    if alacritty_updated:
        notes.append("Alacritty themed")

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


def _reload_running_kitty() -> None:
    pkill = shutil.which("pkill")
    if not pkill:
        return
    subprocess.run([pkill, "-USR1", "-u", str(os.getuid()), "-x", "kitty"], capture_output=True, check=False)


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
        if theme_file.is_file() and not theme_file.is_symlink():
            theme_file.unlink()
            cleaned.append(str(theme_file))
    if cleaned:
        _reload_running_ghostty()
    return cleaned


def cleanup_terminals(xdg_config: Path, home: Path | None = None) -> List[str]:
    """Remove Pigmint wiring and theme files for Ghostty, Kitty, and Alacritty, reloading live terminals."""
    cleaned = cleanup_ghostty(xdg_config, home)

    # Kitty cleanup + live reload
    kitty_cleaned = False
    kitty_cfg = xdg_config / "kitty" / "kitty.conf"
    if remove_marked_block(kitty_cfg, start_marker=_MARKER_START, end_marker=_MARKER_END):
        cleaned.append(str(kitty_cfg))
        kitty_cleaned = True
    kitty_theme = xdg_config / "kitty" / "pigmint.conf"
    if kitty_theme.is_file() and not kitty_theme.is_symlink():
        kitty_theme.unlink()
        cleaned.append(str(kitty_theme))
        kitty_cleaned = True
    if kitty_cleaned:
        _reload_running_kitty()

    # Alacritty cleanup
    alacritty_theme = xdg_config / "alacritty" / "pigmint.toml"
    alacritty_cfg = xdg_config / "alacritty" / "alacritty.toml"
    import_candidates = (
        "~/.config/alacritty/pigmint.toml",
        alacritty_theme.as_posix(),
        str(alacritty_theme),
    )
    if _unwire_alacritty_import(alacritty_cfg, import_candidates):
        cleaned.append(str(alacritty_cfg))
    if alacritty_theme.is_file() and not alacritty_theme.is_symlink():
        alacritty_theme.unlink()
        cleaned.append(str(alacritty_theme))

    return cleaned
