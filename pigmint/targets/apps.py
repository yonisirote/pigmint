"""Application targets: VS Code/VSCodium, Zed, Obsidian, btop, qt5ct/qt6ct, Neovim, custom templates, and user hooks."""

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


def _insert_jsonc_member(raw: str, root: Dict[str, object], key: str, value: object) -> str:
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


def _replace_jsonc_member_value(raw: str, root: Dict[str, object], key: str, value: object) -> Optional[str]:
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


def _update_jsonc_key(settings_path: Path, key: str, value: Optional[object]) -> bool:
    """Update or remove a root JSONC key safely without wiping unparseable settings.json."""
    parsed = _read_jsonc_dict(settings_path)
    if parsed is None:
        # Malformed or exotic JSONC: refuse to overwrite user's settings.json
        return False

    if not settings_path.is_file():
        if value is None:
            return False
        settings_path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(settings_path, json.dumps({key: value}, indent=2) + "\n")
        return True

    raw = settings_path.read_text(encoding="utf-8-sig")
    if raw.strip() == "":
        if value is None:
            return False
        atomic_write_text(settings_path, json.dumps({key: value}, indent=2) + "\n")
        return True

    root = _find_jsonc_root_members(raw)
    if root is None:
        return False

    if value is not None:
        updated = _replace_jsonc_member_value(raw, root, key, value)
        if updated is None:
            updated = _insert_jsonc_member(raw, root, key, value)
        atomic_write_text(settings_path, updated)
        return True

    if key not in parsed:
        return False
    updated = _remove_jsonc_member(raw, root, key)
    if updated is None:
        return False
    atomic_write_text(settings_path, updated)
    return True


def _update_jsonc_color_theme(settings_path: Path, theme_value: Optional[str]) -> bool:
    """Update or remove `workbench.colorTheme` safely without wiping unparseable settings.json."""
    return _update_jsonc_key(settings_path, "workbench.colorTheme", theme_value)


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
        if not _register_vscode_extension(ext_dir, _EXT_ID, version):
            skipped_settings.append(binary)
            continue

        for old in ext_base.glob(f"{_EXT_ID}-*"):
            if old.is_dir() and not old.is_symlink() and old.name != f"{_EXT_ID}-{version}":
                shutil.rmtree(old, ignore_errors=True)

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


_BTOP_THEME_LINE_RE = re.compile(r"^([ \t]*color_theme[ \t]*=[ \t]*)(.*)$", re.MULTILINE)
_INI_SECTION_RE = re.compile(r"^\[([^\]]+)\][ \t]*(?:[#;].*)?$", re.MULTILINE)
_QT_KEYS = ("custom_palette", "color_scheme_path")


def _reload_running_btop() -> None:
    pkill = shutil.which("pkill")
    if not pkill:
        return
    subprocess.run([pkill, "-USR2", "-u", str(os.getuid()), "-x", "btop"], capture_output=True, check=False)


def _find_ini_section_span(text: str, section: str) -> Optional[Tuple[int, int, int]]:
    for match in _INI_SECTION_RE.finditer(text):
        if match.group(1).strip() == section:
            nl = text.find("\n", match.end())
            header_end = len(text) if nl == -1 else nl + 1
            next_match = _INI_SECTION_RE.search(text, header_end)
            section_end = next_match.start() if next_match else len(text)
            return match.start(), header_end, section_end
    return None


def _get_ini_section_key(text: str, section: str, key: str) -> Optional[str]:
    span = _find_ini_section_span(text, section)
    if span is None:
        return None
    _, header_end, section_end = span
    body = text[header_end:section_end]
    pattern = re.compile(rf"^[ \t]*{re.escape(key)}[ \t]*=[ \t]*(.*)$", re.MULTILINE)
    match = pattern.search(body)
    return match.group(1).strip() if match else None


def _set_ini_section_keys(text: str, section: str, updates: Dict[str, Optional[str]]) -> str:
    """Update, insert, or remove keys inside an INI `[section]` while preserving comments and other sections."""
    span = _find_ini_section_span(text, section)
    if span is None:
        to_add = [f"{k}={v}" for k, v in updates.items() if v is not None]
        if not to_add:
            return text
        sep = "\n" if text and not text.endswith("\n") else ""
        return f"{text}{sep}[{section}]\n" + "\n".join(to_add) + "\n"

    _, header_end, section_end = span
    body = text[header_end:section_end]
    lines = body.splitlines(keepends=True)
    seen: set[str] = set()
    new_lines: List[str] = []

    for line in lines:
        stripped = line.lstrip()
        matched_key: Optional[str] = None
        if not stripped.startswith(("#", ";")) and "=" in stripped:
            lhs = stripped.split("=", 1)[0].strip()
            if lhs in updates:
                matched_key = lhs
        if matched_key is not None:
            seen.add(matched_key)
            val = updates[matched_key]
            if val is None:
                continue
            newline = "\n" if line.endswith("\n") else ""
            new_lines.append(f"{matched_key}={val}{newline}")
        else:
            new_lines.append(line)

    missing = [f"{k}={v}\n" for k, v in updates.items() if k not in seen and v is not None]
    if missing:
        if new_lines and not new_lines[-1].endswith("\n"):
            new_lines[-1] += "\n"
        # Insert missing keys before any trailing blank lines separating the next section.
        insert_at = len(new_lines)
        while insert_at > 0 and new_lines[insert_at - 1].strip() == "":
            insert_at -= 1
        new_lines[insert_at:insert_at] = missing

    return text[:header_end] + "".join(new_lines) + text[section_end:]


def _discover_obsidian_vaults(xdg_config: Path) -> List[Path]:
    cfg = xdg_config / "obsidian" / "obsidian.json"
    if not cfg.is_file():
        return []
    try:
        parsed = json.loads(cfg.read_text(encoding="utf-8-sig"))
    except (json.JSONDecodeError, OSError):
        return []
    if not isinstance(parsed, dict) or not isinstance(parsed.get("vaults"), dict):
        return []
    vaults: List[Path] = []
    seen: set[Path] = set()
    for entry in parsed["vaults"].values():
        if not isinstance(entry, dict):
            continue
        raw_path = entry.get("path")
        if not isinstance(raw_path, str) or not raw_path.strip():
            continue
        vault = Path(raw_path).expanduser()
        if not vault.is_dir() or not (vault / ".obsidian").is_dir():
            continue
        try:
            resolved = vault.resolve()
        except OSError:
            resolved = vault
        if resolved in seen:
            continue
        seen.add(resolved)
        vaults.append(vault)
    return vaults


def _strip_btop_value(raw_rhs: str) -> str:
    """Extract the unquoted color_theme value from a btop.conf RHS, ignoring inline # comments."""
    val = raw_rhs.strip()
    if val.startswith(('"', "'")):
        quote = val[0]
        end = val.find(quote, 1)
        if end != -1:
            return val[1:end]
    hash_idx = val.find("#")
    if hash_idx != -1:
        val = val[:hash_idx].strip()
    return val.strip('"\'')


def _update_btop_conf(btop_conf: Path, theme_path: Path) -> bool:
    if not btop_conf.is_file():
        return False
    raw = btop_conf.read_text(encoding="utf-8")
    new_line = f'color_theme = "{theme_path}"'
    match = _BTOP_THEME_LINE_RE.search(raw)
    if match:
        if _strip_btop_value(match.group(2)) == str(theme_path):
            return False
        updated = raw[: match.start()] + new_line + raw[match.end() :]
    else:
        sep = "\n" if raw and not raw.endswith("\n") else ""
        updated = f"{raw}{sep}{new_line}\n"
    atomic_write_text(btop_conf, updated)
    return True


def _restore_btop_conf(btop_conf: Path, saved: Optional[Dict[str, object]], theme_path: Path) -> bool:
    if not btop_conf.is_file():
        return False
    raw = btop_conf.read_text(encoding="utf-8")
    match = _BTOP_THEME_LINE_RE.search(raw)
    if not match:
        return False
    current_val = _strip_btop_value(match.group(2))
    if current_val != str(theme_path) and not current_val.endswith("/btop/themes/pigmint.theme"):
        return False
    if saved and saved.get("existed") and isinstance(saved.get("line"), str):
        updated = raw[: match.start()] + saved["line"] + raw[match.end() :]
    else:
        start = match.start()
        end = match.end()
        if end < len(raw) and raw[end] == "\n":
            end += 1
        updated = raw[:start] + raw[end:]
    atomic_write_text(btop_conf, updated)
    return True


def snapshot_apps(paths: PigmintPaths) -> Dict[str, object]:
    """Capture original app theme settings (btop, qt5ct/qt6ct, Zed, Obsidian vaults) before first apply."""
    xdg_config = paths.config_dir.parent
    snap: Dict[str, object] = {}

    btop_conf = xdg_config / "btop" / "btop.conf"
    btop_theme = xdg_config / "btop" / "themes" / "pigmint.theme"
    if btop_conf.is_file():
        try:
            raw = btop_conf.read_text(encoding="utf-8")
            match = _BTOP_THEME_LINE_RE.search(raw)
            if match:
                rhs = match.group(2).strip().strip('"\'')
                if rhs != str(btop_theme) and not rhs.endswith("/btop/themes/pigmint.theme"):
                    snap["btop"] = {"existed": True, "line": match.group(0)}
            else:
                snap["btop"] = {"existed": False, "line": None}
        except OSError:
            pass

    qt_snap: Dict[str, Dict[str, Optional[str]]] = {}
    for qt_name in ("qt5ct", "qt6ct"):
        qt_conf = xdg_config / qt_name / f"{qt_name}.conf"
        qt_theme = xdg_config / qt_name / "colors" / "pigmint.conf"
        if not qt_conf.is_file():
            continue
        try:
            raw = qt_conf.read_text(encoding="utf-8")
            cur_scheme = _get_ini_section_key(raw, "Appearance", "color_scheme_path")
            if cur_scheme and (cur_scheme == str(qt_theme) or cur_scheme.endswith(f"/{qt_name}/colors/pigmint.conf")):
                continue
            qt_snap[qt_name] = {k: _get_ini_section_key(raw, "Appearance", k) for k in _QT_KEYS}
        except OSError:
            continue
    if qt_snap:
        snap["qtct"] = qt_snap

    zed_settings = xdg_config / "zed" / "settings.json"
    if zed_settings.is_file():
        parsed = _read_jsonc_dict(zed_settings)
        if parsed is not None and parsed.get("theme") != "Pigmint":
            snap["zed"] = {"has_key": "theme" in parsed, "value": parsed.get("theme")}

    vaults = _discover_obsidian_vaults(xdg_config)
    if vaults:
        snap["obsidian_vaults"] = [str(v) for v in vaults]

    return snap


def apply_apps(ctx: TargetContext) -> TargetResult:
    """Apply btop, qt5ct/qt6ct, Neovim, Zed, Obsidian, and user custom templates."""
    if ctx.dry_run:
        return TargetResult(
            name="apps",
            status="applied",
            message="Would render btop, qtct, neovim, zed, obsidian, and custom templates",
        )

    written: List[str] = []
    xdg_config = ctx.paths.config_dir.parent

    # 1. btop (live activation + SIGUSR2 reload)
    btop_rendered = render_named_template("btop.theme.tpl", ctx.palette, ctx.paths.user_templates_dir)
    state_btop = ctx.paths.current_dir / "btop.theme"
    atomic_write_text(state_btop, btop_rendered)
    written.append(str(state_btop))
    if shutil.which("btop") or (xdg_config / "btop").exists():
        btop_dest = xdg_config / "btop" / "themes" / "pigmint.theme"
        atomic_write_text(btop_dest, btop_rendered)
        written.append(str(btop_dest))
        btop_conf = xdg_config / "btop" / "btop.conf"
        if _update_btop_conf(btop_conf, btop_dest):
            written.append(str(btop_conf))
        _reload_running_btop()

    # 2. qt5ct & qt6ct (with [Appearance] wiring)
    qt_rendered = render_named_template("qtct.conf.tpl", ctx.palette, ctx.paths.user_templates_dir)
    state_qt = ctx.paths.current_dir / "qtct.conf"
    atomic_write_text(state_qt, qt_rendered)
    written.append(str(state_qt))
    for qt_dir in ("qt5ct", "qt6ct"):
        if shutil.which(qt_dir) or (xdg_config / qt_dir).exists():
            qt_dest = xdg_config / qt_dir / "colors" / "pigmint.conf"
            atomic_write_text(qt_dest, qt_rendered)
            written.append(str(qt_dest))
            qt_conf = xdg_config / qt_dir / f"{qt_dir}.conf"
            if qt_conf.is_file():
                try:
                    raw_qt = qt_conf.read_text(encoding="utf-8")
                except (OSError, UnicodeDecodeError):
                    continue
                updated_qt = _set_ini_section_keys(
                    raw_qt,
                    "Appearance",
                    {"custom_palette": "true", "color_scheme_path": str(qt_dest)},
                )
                atomic_write_text(qt_conf, updated_qt)
                written.append(str(qt_conf))

    # 3. Neovim
    nvim_rendered = render_named_template("neovim.lua.tpl", ctx.palette, ctx.paths.user_templates_dir)
    state_nvim = ctx.paths.current_dir / "neovim.lua"
    atomic_write_text(state_nvim, nvim_rendered)
    written.append(str(state_nvim))
    if (xdg_config / "nvim").is_dir():
        nvim_dest = xdg_config / "nvim" / "colors" / "pigmint.lua"
        atomic_write_text(nvim_dest, nvim_rendered)
        written.append(str(nvim_dest))

    # 4. Zed Editor
    zed_rendered = render_named_template("zed-theme.json.tpl", ctx.palette, ctx.paths.user_templates_dir)
    state_zed = ctx.paths.current_dir / "zed-theme.json"
    atomic_write_text(state_zed, zed_rendered)
    written.append(str(state_zed))
    if shutil.which("zed") or shutil.which("zeditor") or (xdg_config / "zed").exists():
        zed_theme_dest = xdg_config / "zed" / "themes" / "pigmint.json"
        atomic_write_text(zed_theme_dest, zed_rendered)
        written.append(str(zed_theme_dest))
        zed_settings = xdg_config / "zed" / "settings.json"
        if _update_jsonc_key(zed_settings, "theme", "Pigmint"):
            written.append(str(zed_settings))

    # 5. Obsidian CSS snippet
    obsidian_rendered = render_named_template("obsidian.css.tpl", ctx.palette, ctx.paths.user_templates_dir)
    state_obsidian = ctx.paths.current_dir / "obsidian.css"
    atomic_write_text(state_obsidian, obsidian_rendered)
    written.append(str(state_obsidian))
    for vault in _discover_obsidian_vaults(xdg_config):
        snippet_dest = vault / ".obsidian" / "snippets" / "pigmint.css"
        atomic_write_text(snippet_dest, obsidian_rendered)
        written.append(str(snippet_dest))

    # 6. User custom templates with `# pigmint-output: <path>`
    custom_templates = discover_custom_templates(ctx.paths.user_templates_dir)
    for ct in custom_templates:
        rendered = render_custom_template(ct.template_path, ctx.palette)
        atomic_write_text(ct.output_path, rendered)
        written.append(str(ct.output_path))

    msg = f"Updated apps ({len(custom_templates)} custom template(s))"
    return TargetResult(name="apps", status="applied", message=msg, files_written=written)


def cleanup_apps(paths: PigmintPaths, apps_backup: Optional[Dict[str, object]] = None) -> List[str]:
    """Restore app config edits and remove generated btop, qt5ct/qt6ct, Neovim, Zed, and Obsidian theme files."""
    xdg_config = paths.config_dir.parent
    backup = apps_backup if isinstance(apps_backup, dict) else {}
    cleaned: List[str] = []

    # Restore btop.conf & reload running btop
    btop_conf = xdg_config / "btop" / "btop.conf"
    btop_theme = xdg_config / "btop" / "themes" / "pigmint.theme"
    btop_saved = backup.get("btop") if isinstance(backup.get("btop"), dict) else None
    if _restore_btop_conf(btop_conf, btop_saved, btop_theme):
        cleaned.append(str(btop_conf))
        _reload_running_btop()

    # Restore qt5ct.conf / qt6ct.conf
    qt_backup = backup.get("qtct") if isinstance(backup.get("qtct"), dict) else {}
    for qt_name in ("qt5ct", "qt6ct"):
        qt_conf = xdg_config / qt_name / f"{qt_name}.conf"
        qt_theme = xdg_config / qt_name / "colors" / "pigmint.conf"
        if not qt_conf.is_file():
            continue
        try:
            raw = qt_conf.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        cur_scheme = _get_ini_section_key(raw, "Appearance", "color_scheme_path")
        if cur_scheme and (cur_scheme == str(qt_theme) or cur_scheme.endswith(f"/{qt_name}/colors/pigmint.conf")):
            saved_keys = qt_backup.get(qt_name) if isinstance(qt_backup.get(qt_name), dict) else {}
            restore_map: Dict[str, Optional[str]] = {
                k: (str(saved_keys[k]) if saved_keys.get(k) is not None else None)
                for k in _QT_KEYS
            }
            updated_qt = _set_ini_section_keys(raw, "Appearance", restore_map)
            if updated_qt != raw:
                atomic_write_text(qt_conf, updated_qt)
                cleaned.append(str(qt_conf))

    # Restore Zed settings.json
    zed_settings = xdg_config / "zed" / "settings.json"
    if zed_settings.is_file():
        parsed = _read_jsonc_dict(zed_settings)
        if parsed is not None and parsed.get("theme") == "Pigmint":
            zed_saved = backup.get("zed") if isinstance(backup.get("zed"), dict) else {}
            restore_val = zed_saved.get("value") if zed_saved.get("has_key") else None
            if _update_jsonc_key(zed_settings, "theme", restore_val):
                cleaned.append(str(zed_settings))

    # Remove generated theme/snippet files
    candidates: List[Path] = [
        btop_theme,
        xdg_config / "qt5ct" / "colors" / "pigmint.conf",
        xdg_config / "qt6ct" / "colors" / "pigmint.conf",
        xdg_config / "nvim" / "colors" / "pigmint.lua",
        xdg_config / "zed" / "themes" / "pigmint.json",
        xdg_config / "tilix" / "schemes" / "pigmint.json",
        xdg_config / "wezterm" / "colors" / "pigmint.toml",
    ]
    obsidian_vaults: List[Path] = list(_discover_obsidian_vaults(xdg_config))
    saved_vaults = backup.get("obsidian_vaults")
    if isinstance(saved_vaults, list):
        for sv in saved_vaults:
            if isinstance(sv, str) and sv:
                obsidian_vaults.append(Path(sv))
    seen_snippets: set[Path] = set()
    for vault in obsidian_vaults:
        snippet = vault / ".obsidian" / "snippets" / "pigmint.css"
        if snippet not in seen_snippets:
            seen_snippets.add(snippet)
            candidates.append(snippet)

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
    try:
        hooks = sorted(ctx.paths.hooks_dir.iterdir())
    except OSError:
        return 0
    for hook in hooks:
        if hook.is_file() and os.access(hook, os.X_OK):
            try:
                subprocess.run([str(hook)], env=hook_env, timeout=15, check=False)
                hooks_ran += 1
            except (OSError, subprocess.SubprocessError):
                continue
    return hooks_ran
