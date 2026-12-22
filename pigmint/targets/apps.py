"""Application targets: VS Code/VSCodium, btop, qt5ct/qt6ct, Neovim, custom templates, and user hooks."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import zlib
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from pigmint.state import PigmintPaths
from pigmint.targets.base import TargetContext, TargetResult, atomic_write_text
from pigmint.templates import (
    discover_custom_templates,
    render_custom_template,
    render_named_template,
)

_EXT_ID = "local.pigmint-theme"


def _strip_jsonc(raw: str) -> str:
    """Strip // and /* */ comments and trailing commas safely outside JSON string literals."""
    no_comments: List[str] = []
    in_str = False
    escaped = False
    i = 0
    n = len(raw)
    while i < n:
        ch = raw[i]
        if in_str:
            no_comments.append(ch)
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_str = False
            i += 1
            continue
        if ch == '"':
            in_str = True
            no_comments.append(ch)
            i += 1
            continue
        if ch == "/" and i + 1 < n and raw[i + 1] == "/":
            nl = raw.find("\n", i)
            i = n if nl == -1 else nl
            continue
        if ch == "/" and i + 1 < n and raw[i + 1] == "*":
            end = raw.find("*/", i + 2)
            i = n if end == -1 else end + 2
            continue
        no_comments.append(ch)
        i += 1

    # Second string-aware pass to remove trailing commas before '}' or ']'
    s = "".join(no_comments)
    out: List[str] = []
    in_str = False
    escaped = False
    i = 0
    n = len(s)
    while i < n:
        ch = s[i]
        if in_str:
            out.append(ch)
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_str = False
            i += 1
            continue
        if ch == '"':
            in_str = True
            out.append(ch)
            i += 1
            continue
        if ch == ",":
            j = i + 1
            while j < n and s[j] in " \t\r\n":
                j += 1
            if j < n and s[j] in "}]":
                i += 1
                continue
        out.append(ch)
        i += 1
    return "".join(out)


def _editor_specs(paths: PigmintPaths) -> Tuple[Tuple[str, Path, Path], ...]:
    xdg_config = paths.config_dir.parent
    return (
        ("code", paths.home / ".vscode" / "extensions", xdg_config / "Code" / "User" / "settings.json"),
        ("codium", paths.home / ".vscode-oss" / "extensions", xdg_config / "VSCodium" / "User" / "settings.json"),
    )


def _read_jsonc_dict(path: Path) -> Optional[Dict[str, object]]:
    """Parse a JSONC file into a dict, or return None if missing/malformed (never clobbering)."""
    if not path.is_file():
        return {}
    try:
        raw = path.read_text(encoding="utf-8-sig")
        if raw.strip() == "":
            return {}
        parsed = json.loads(_strip_jsonc(raw))
        return parsed if isinstance(parsed, dict) else None
    except (json.JSONDecodeError, OSError):
        return None


def _skip_jsonc_trivia(text: str, index: int) -> int:
    """Advance past whitespace and // or /* */ comments."""
    n = len(text)
    i = index
    while i < n:
        ch = text[i]
        if ch in " \t\r\n":
            i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            nl = text.find("\n", i + 2)
            i = n if nl == -1 else nl + 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            end = text.find("*/", i + 2)
            i = n if end == -1 else end + 2
            continue
        break
    return i


def _scan_jsonc_string_end(text: str, index: int) -> int:
    n = len(text)
    i = index + 1
    while i < n:
        ch = text[i]
        if ch == "\\":
            i += 2
            continue
        if ch == '"':
            return i + 1
        i += 1
    return n


def _find_jsonc_matching(text: str, index: int) -> int:
    open_ch = text[index]
    close_ch = "}" if open_ch == "{" else "]"
    n = len(text)
    depth = 0
    i = index
    while i < n:
        ch = text[i]
        if ch == '"':
            i = _scan_jsonc_string_end(text, i)
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "/":
            nl = text.find("\n", i + 2)
            i = n if nl == -1 else nl + 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] == "*":
            end = text.find("*/", i + 2)
            i = n if end == -1 else end + 2
            continue
        if ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def _scan_jsonc_value_end(text: str, index: int) -> int:
    n = len(text)
    if index >= n:
        return index
    ch = text[index]
    if ch == '"':
        return _scan_jsonc_string_end(text, index)
    if ch in "{[":
        end = _find_jsonc_matching(text, index)
        return n if end == -1 else end + 1
    i = index
    while i < n and text[i] not in ",}] \t\r\n/":
        i += 1
    return i


def _find_jsonc_root_members(raw: str) -> Optional[Dict[str, object]]:
    n = len(raw)
    root_open = _skip_jsonc_trivia(raw, 0)
    if root_open >= n or raw[root_open] != "{":
        return None
    root_close = _find_jsonc_matching(raw, root_open)
    if root_close == -1:
        return None
    members: List[Dict[str, object]] = []
    pos = root_open + 1
    while True:
        pos = _skip_jsonc_trivia(raw, pos)
        if pos >= root_close:
            break
        if raw[pos] == ",":
            pos += 1
            continue
        if raw[pos] != '"':
            return None
        key_start = pos
        key_end = _scan_jsonc_string_end(raw, pos)
        try:
            key = json.loads(raw[key_start:key_end])
        except json.JSONDecodeError:
            return None
        colon = _skip_jsonc_trivia(raw, key_end)
        if colon >= root_close or raw[colon] != ":":
            return None
        value_start = _skip_jsonc_trivia(raw, colon + 1)
        value_end = _scan_jsonc_value_end(raw, value_start)
        after = _skip_jsonc_trivia(raw, value_end)
        comma: Optional[int] = None
        if after < root_close and raw[after] == ",":
            comma = after
            pos = after + 1
        else:
            pos = after
        members.append(
            {
                "key": key,
                "key_start": key_start,
                "key_end": key_end,
                "value_start": value_start,
                "value_end": value_end,
                "comma": comma,
            }
        )
    return {"open": root_open, "close": root_close, "members": members}


def _insert_jsonc_member(raw: str, root: Dict[str, object], key: str, value: str) -> str:
    members: List[Dict[str, object]] = root["members"]  # type: ignore[assignment]
    root_open = int(root["open"])  # type: ignore[arg-type]
    close = int(root["close"])  # type: ignore[arg-type]
    prop = f"{json.dumps(key)}: {json.dumps(value)}"
    if members:
        first_key = int(members[0]["key_start"])
        line_start = raw.rfind("\n", 0, first_key) + 1
        prefix = raw[line_start:first_key]
        member_indent = prefix if prefix and not prefix.strip() else "  "
    else:
        close_line_start = raw.rfind("\n", 0, close) + 1
        before_close = raw[close_line_start:close]
        if close_line_start > root_open and before_close.strip() == "":
            member_indent = (before_close + "  ") if before_close else "  "
        else:
            member_indent = "  "

    add_comma = bool(members) and members[-1].get("comma") is None
    close_line_start = raw.rfind("\n", 0, close) + 1
    before_close = raw[close_line_start:close]
    if close_line_start > root_open and before_close.strip() == "":
        insert_at = close_line_start
        insertion = f"{member_indent}{prop}\n"
    else:
        insert_at = close
        prefix_nl = "" if raw[:insert_at].endswith("\n") else "\n"
        insertion = f"{prefix_nl}{member_indent}{prop}\n"
    updated = raw[:insert_at] + insertion + raw[insert_at:]
    if add_comma:
        last_value_end = int(members[-1]["value_end"])
        updated = updated[:last_value_end] + "," + updated[last_value_end:]
    return updated


def _replace_jsonc_member_value(raw: str, root: Dict[str, object], key: str, value: str) -> Optional[str]:
    members: List[Dict[str, object]] = root["members"]  # type: ignore[assignment]
    for member in members:
        if member["key"] == key:
            start = int(member["value_start"])
            end = int(member["value_end"])
            return raw[:start] + json.dumps(value) + raw[end:]
    return None


def _remove_jsonc_member(raw: str, root: Dict[str, object], key: str) -> Optional[str]:
    members: List[Dict[str, object]] = root["members"]  # type: ignore[assignment]
    for idx, member in enumerate(members):
        if member["key"] != key:
            continue
        key_start = int(member["key_start"])
        value_end = int(member["value_end"])
        comma = member.get("comma")
        end_after = (int(comma) + 1) if comma is not None else value_end
        line_start = raw.rfind("\n", 0, key_start) + 1
        own_line = raw[line_start:key_start].strip() == ""
        line_end = raw.find("\n", end_after)
        if line_end == -1:
            line_end = len(raw)
        tail = raw[end_after:line_end]
        ranges: List[Tuple[int, int]] = []
        if own_line and tail.strip() == "":
            ranges.append((line_start, min(line_end + 1, len(raw))))
        else:
            ranges.append((key_start, end_after))
        if idx == len(members) - 1 and comma is None and idx > 0:
            prev_comma = members[idx - 1].get("comma")
            if prev_comma is not None:
                ranges.append((int(prev_comma), int(prev_comma) + 1))
        updated = raw
        for start, end in sorted(ranges, reverse=True):
            updated = updated[:start] + updated[end:]
        return updated
    return None


def _update_jsonc_color_theme(settings_path: Path, theme_value: Optional[str]) -> bool:
    """Update or remove `workbench.colorTheme` safely without wiping unparseable settings.json."""
    parsed = _read_jsonc_dict(settings_path)
    if parsed is None:
        # Malformed or exotic JSONC: refuse to overwrite user's settings.json
        return False

    if not settings_path.is_file():
        if theme_value is None:
            return False
        settings_path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(settings_path, json.dumps({"workbench.colorTheme": theme_value}, indent=2) + "\n")
        return True

    raw = settings_path.read_text(encoding="utf-8-sig")
    if raw.strip() == "":
        if theme_value is None:
            return False
        atomic_write_text(settings_path, json.dumps({"workbench.colorTheme": theme_value}, indent=2) + "\n")
        return True

    root = _find_jsonc_root_members(raw)
    if root is None:
        return False

    if theme_value is not None:
        updated = _replace_jsonc_member_value(raw, root, "workbench.colorTheme", theme_value)
        if updated is None:
            updated = _insert_jsonc_member(raw, root, "workbench.colorTheme", theme_value)
        atomic_write_text(settings_path, updated)
        return True

    # Removing workbench.colorTheme on reset
    if "workbench.colorTheme" not in parsed:
        return False
    updated = _remove_jsonc_member(raw, root, "workbench.colorTheme")
    if updated is None:
        return False
    atomic_write_text(settings_path, updated)
    return True


def snapshot_vscode_themes(paths: PigmintPaths) -> Dict[str, Optional[str]]:
    """Capture original `workbench.colorTheme` per editor before first apply."""
    snap: Dict[str, Optional[str]] = {}
    for binary, _, settings_path in _editor_specs(paths):
        if not settings_path.is_file():
            continue
        parsed = _read_jsonc_dict(settings_path)
        if parsed is None:
            continue
        val = parsed.get("workbench.colorTheme")
        if val != "Pigmint":
            snap[binary] = str(val) if isinstance(val, str) else None
    return snap


def _register_vscode_extension(ext_dir: Path, ext_id: str, version: str) -> bool:
    ext_base = ext_dir.parent
    extensions_file = ext_base / "extensions.json"
    obsolete_file = ext_base / ".obsolete"

    if obsolete_file.is_file():
        try:
            obs = json.loads(obsolete_file.read_text(encoding="utf-8-sig"))
            if isinstance(obs, dict):
                obs.pop(f"{ext_id}-{version}", None)
                if obs:
                    atomic_write_text(obsolete_file, json.dumps(obs))
                else:
                    obsolete_file.unlink()
        except (json.JSONDecodeError, OSError):
            pass

    entries: List[dict] = []
    if extensions_file.is_file():
        try:
            loaded = json.loads(extensions_file.read_text(encoding="utf-8-sig"))
            if not isinstance(loaded, list):
                return False
            entries = [e for e in loaded if e.get("identifier", {}).get("id") != ext_id]
        except (json.JSONDecodeError, OSError):
            # Refuse to clobber a corrupted/locked extensions.json
            return False

    entries.append(
        {
            "identifier": {"id": ext_id},
            "version": version,
            "location": {
                "$mid": 1,
                "fsPath": str(ext_dir),
                "external": f"file://{ext_dir}",
                "path": str(ext_dir),
                "scheme": "file",
            },
            "relativeLocation": ext_dir.name,
        }
    )
    atomic_write_text(extensions_file, json.dumps(entries, indent=2) + "\n")
    return True


def _unregister_vscode_extension(ext_base: Path, ext_id: str) -> bool:
    extensions_file = ext_base / "extensions.json"
    if not extensions_file.is_file():
        return False
    try:
        loaded = json.loads(extensions_file.read_text(encoding="utf-8-sig"))
        if not isinstance(loaded, list):
            return False
    except (json.JSONDecodeError, OSError):
        return False
    filtered = [e for e in loaded if e.get("identifier", {}).get("id") != ext_id]
    if len(filtered) == len(loaded):
        return False
    atomic_write_text(extensions_file, json.dumps(filtered, indent=2) + "\n")
    return True


def apply_vscode(ctx: TargetContext) -> TargetResult:
    """Install Omarchy-style `_watch: true` VS Code / VSCodium extension when present."""
    if ctx.dry_run:
        return TargetResult(name="vscode", status="applied", message="Would sync VS Code / VSCodium theme")

    theme_json = render_named_template(
        "vscode-theme.json.tpl",
        ctx.palette,
        user_templates_dir=ctx.paths.user_templates_dir,
    )
    state_file = ctx.paths.current_dir / "vscode-theme.json"
    atomic_write_text(state_file, theme_json)
    written = [str(state_file)]

    crc = zlib.crc32(theme_json.encode("utf-8")) & 0xFFFFFFFF
    version = f"1.0.{crc}"
    ui_theme = "vs-dark" if ctx.palette.mode == "dark" else "vs"

    synced_editors: List[str] = []
    skipped_settings: List[str] = []
    for binary, ext_base, settings_path in _editor_specs(ctx.paths):
        if not (shutil.which(binary) or ext_base.exists() or settings_path.parent.exists()):
            continue

        ext_base.mkdir(parents=True, exist_ok=True)
        for old in ext_base.glob(f"{_EXT_ID}-*"):
            if old.is_dir() and not old.is_symlink() and old.name != f"{_EXT_ID}-{version}":
                shutil.rmtree(old, ignore_errors=True)

        ext_dir = ext_base / f"{_EXT_ID}-{version}"
        (ext_dir / "themes").mkdir(parents=True, exist_ok=True)
        theme_dest = ext_dir / "themes" / "pigmint-color-theme.json"
        atomic_write_text(theme_dest, theme_json)

        pkg_json = {
            "name": "pigmint-theme",
            "displayName": "Pigmint",
            "description": "Dynamic wallpaper-derived color theme",
            "publisher": "local",
            "version": version,
            "engines": {"vscode": "^1.70.0"},
            "categories": ["Themes"],
            "contributes": {
                "themes": [
                    {
                        "label": "Pigmint",
                        "uiTheme": ui_theme,
                        "path": "./themes/pigmint-color-theme.json",
                        "_watch": True,
                    }
                ]
            },
        }
        atomic_write_text(ext_dir / "package.json", json.dumps(pkg_json, indent=2) + "\n")
        _register_vscode_extension(ext_dir, _EXT_ID, version)
        written.extend([str(theme_dest), str(ext_dir / "package.json")])

        if _update_jsonc_color_theme(settings_path, "Pigmint"):
            written.append(str(settings_path))
            synced_editors.append(binary)
        else:
            skipped_settings.append(binary)

    if synced_editors:
        msg = f"Synced {', '.join(synced_editors)}"
    elif skipped_settings:
        msg = f"Installed extension only (kept unparseable settings.json for {', '.join(skipped_settings)})"
    else:
        msg = "Rendered vscode-theme.json (editor not detected)"
    return TargetResult(name="vscode", status="applied", message=msg, files_written=written)


def cleanup_vscode(paths: PigmintPaths, vscode_backup: Optional[Dict[str, Optional[str]]] = None) -> List[str]:
    """Restore previous VS Code/VSCodium colorTheme and remove Pigmint extension directories."""
    cleaned: List[str] = []
    backup = vscode_backup or {}
    for binary, ext_base, settings_path in _editor_specs(paths):
        if ext_base.is_dir():
            for ext_dir in ext_base.glob(f"{_EXT_ID}-*"):
                if ext_dir.is_dir() and not ext_dir.is_symlink():
                    shutil.rmtree(ext_dir, ignore_errors=True)
                    cleaned.append(str(ext_dir))
            if _unregister_vscode_extension(ext_base, _EXT_ID):
                cleaned.append(str(ext_base / "extensions.json"))

        if settings_path.is_file():
            parsed = _read_jsonc_dict(settings_path)
            if parsed is not None and parsed.get("workbench.colorTheme") == "Pigmint":
                orig = backup.get(binary)
                if _update_jsonc_color_theme(settings_path, orig):
                    cleaned.append(str(settings_path))
    return cleaned


def apply_apps(ctx: TargetContext) -> TargetResult:
    """Apply btop, qt5ct/qt6ct, Neovim, and user custom templates."""
    if ctx.dry_run:
        return TargetResult(name="apps", status="applied", message="Would render btop, qtct, neovim, and custom templates")

    written: List[str] = []
    xdg_config = ctx.paths.config_dir.parent

    # 1. btop
    btop_rendered = render_named_template("btop.theme.tpl", ctx.palette, ctx.paths.user_templates_dir)
    state_btop = ctx.paths.current_dir / "btop.theme"
    atomic_write_text(state_btop, btop_rendered)
    written.append(str(state_btop))
    if shutil.which("btop") or (xdg_config / "btop").exists():
        btop_dest = xdg_config / "btop" / "themes" / "pigmint.theme"
        atomic_write_text(btop_dest, btop_rendered)
        written.append(str(btop_dest))

    # 2. qt5ct & qt6ct
    qt_rendered = render_named_template("qtct.conf.tpl", ctx.palette, ctx.paths.user_templates_dir)
    state_qt = ctx.paths.current_dir / "qtct.conf"
    atomic_write_text(state_qt, qt_rendered)
    written.append(str(state_qt))
    for qt_dir in ("qt5ct", "qt6ct"):
        if shutil.which(qt_dir) or (xdg_config / qt_dir).exists():
            qt_dest = xdg_config / qt_dir / "colors" / "pigmint.conf"
            atomic_write_text(qt_dest, qt_rendered)
            written.append(str(qt_dest))

    # 3. Neovim
    nvim_rendered = render_named_template("neovim.lua.tpl", ctx.palette, ctx.paths.user_templates_dir)
    state_nvim = ctx.paths.current_dir / "neovim.lua"
    atomic_write_text(state_nvim, nvim_rendered)
    written.append(str(state_nvim))
    if (xdg_config / "nvim").is_dir():
        nvim_dest = xdg_config / "nvim" / "colors" / "pigmint.lua"
        atomic_write_text(nvim_dest, nvim_rendered)
        written.append(str(nvim_dest))

    # 4. User custom templates with `# pigmint-output: <path>`
    custom_templates = discover_custom_templates(ctx.paths.user_templates_dir)
    for ct in custom_templates:
        rendered = render_custom_template(ct.template_path, ctx.palette)
        atomic_write_text(ct.output_path, rendered)
        written.append(str(ct.output_path))

    msg = f"Updated apps ({len(custom_templates)} custom template(s))"
    return TargetResult(name="apps", status="applied", message=msg, files_written=written)


def cleanup_apps(paths: PigmintPaths) -> List[str]:
    """Remove generated btop, qt5ct/qt6ct, and Neovim theme files."""
    xdg_config = paths.config_dir.parent
    candidates = (
        xdg_config / "btop" / "themes" / "pigmint.theme",
        xdg_config / "qt5ct" / "colors" / "pigmint.conf",
        xdg_config / "qt6ct" / "colors" / "pigmint.conf",
        xdg_config / "nvim" / "colors" / "pigmint.lua",
        xdg_config / "kitty" / "pigmint.conf",
        xdg_config / "alacritty" / "pigmint.toml",
        xdg_config / "tilix" / "schemes" / "pigmint.json",
        xdg_config / "wezterm" / "colors" / "pigmint.toml",
    )
    cleaned: List[str] = []
    for fpath in candidates:
        if fpath.is_file() and not fpath.is_symlink():
            fpath.unlink()
            cleaned.append(str(fpath))
    return cleaned


def run_user_hooks(ctx: TargetContext) -> int:
    """Run executable user hooks in ~/.config/pigmint/hooks.d/ after all targets finish."""
    if ctx.dry_run or not ctx.paths.hooks_dir.is_dir():
        return 0
    hook_env = dict(os.environ)
    hook_env.update(
        {
            "PIGMINT_THEME_DIR": str(ctx.paths.current_dir),
            "PIGMINT_WALLPAPER": ctx.palette.wallpaper,
            "PIGMINT_MODE": ctx.palette.mode,
            "PIGMINT_ACCENT": ctx.palette.accent,
            "PIGMINT_THEME_NAME": ctx.theme_name,
        }
    )
    hooks_ran = 0
    for hook in sorted(ctx.paths.hooks_dir.iterdir()):
        if hook.is_file() and os.access(hook, os.X_OK):
            try:
                subprocess.run([str(hook)], env=hook_env, timeout=15, check=False)
                hooks_ran += 1
            except (OSError, subprocess.SubprocessError):
                continue
    return hooks_ran
