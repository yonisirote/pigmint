"""T3 Code live theme target (~/.t3/userdata/themes/pigmint.json + settings.json)."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

from pigmint.state import PigmintPaths
from pigmint.targets.base import TargetContext, TargetResult, atomic_write_text
from pigmint.templates import render_named_template

_THEME_FILENAME = "pigmint.json"
_SETTINGS_KEYS = (
    "defaultTheme",
    "defaultThemeSetAt",
    "defaultAppearance",
    "defaultAppearanceSetAt",
)


def _resolve_userdata_dir(paths: PigmintPaths) -> Path:
    env_dir = os.environ.get("PIGMINT_T3_USERDATA_DIR")
    if env_dir:
        return Path(env_dir).expanduser()
    return paths.home / ".t3" / "userdata"


def _is_t3code_detected(paths: PigmintPaths, userdata_dir: Path) -> bool:
    if userdata_dir.is_dir():
        return True
    if (paths.home / ".t3").is_dir():
        return True
    return False


def _read_settings_dict(settings_path: Path) -> Optional[Dict[str, object]]:
    """Return parsed JSON dict, {} if missing, or None if malformed / non-dict."""
    if not settings_path.exists():
        return {}
    if settings_path.is_symlink() and not settings_path.is_file():
        return None
    try:
        data = json.loads(settings_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    return data


def snapshot_t3code(paths: PigmintPaths) -> Dict[str, object]:
    """Snapshot pre-Pigmint T3 Code theme keys from settings.json if present and valid."""
    userdata_dir = _resolve_userdata_dir(paths)
    settings_path = userdata_dir / "settings.json"
    if not settings_path.is_file():
        return {}
    data = _read_settings_dict(settings_path)
    if data is None or data.get("defaultTheme") == "pigmint":
        return {}
    return {
        "keys": {
            key: {"present": key in data, "value": data.get(key)}
            for key in _SETTINGS_KEYS
        }
    }


def apply_t3code(ctx: TargetContext) -> TargetResult:
    """Render t3code-theme.json and activate it in T3 Code when installed."""
    userdata_dir = _resolve_userdata_dir(ctx.paths)
    detected = _is_t3code_detected(ctx.paths, userdata_dir)

    if ctx.dry_run:
        target_msg = (
            f"Would write {userdata_dir / 'themes' / _THEME_FILENAME} and update settings.json"
            if detected
            else "Would render t3code-theme.json (T3 Code not detected)"
        )
        return TargetResult(name="t3code", status="applied", message=target_msg)

    rendered = render_named_template(
        "t3code-theme.json.tpl",
        ctx.palette,
        user_templates_dir=ctx.paths.user_templates_dir,
    )
    rendered_path = ctx.paths.current_dir / "t3code-theme.json"
    files_written: List[str] = []
    atomic_write_text(rendered_path, rendered)
    files_written.append(str(rendered_path))

    if not detected:
        return TargetResult(
            name="t3code",
            status="applied",
            message="Rendered t3code-theme.json (T3 Code not detected)",
            files_written=files_written,
        )

    theme_path = userdata_dir / "themes" / _THEME_FILENAME
    atomic_write_text(theme_path, rendered)
    files_written.append(str(theme_path))

    settings_path = userdata_dir / "settings.json"
    data = _read_settings_dict(settings_path)
    if data is None:
        return TargetResult(
            name="t3code",
            status="applied",
            message="Wrote themes/pigmint.json (skipped malformed settings.json)",
            files_written=files_written,
        )

    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    data["defaultTheme"] = "pigmint"
    data["defaultAppearance"] = ctx.palette.mode
    data["defaultThemeSetAt"] = now_iso
    data["defaultAppearanceSetAt"] = now_iso
    atomic_write_text(settings_path, json.dumps(data, indent=2) + "\n")
    files_written.append(str(settings_path))

    return TargetResult(
        name="t3code",
        status="applied",
        message=f"Activated T3 Code theme 'pigmint' ({ctx.palette.mode})",
        files_written=files_written,
    )


def cleanup_t3code(
    paths: PigmintPaths,
    t3code_backup: Optional[Dict[str, object]] = None,
) -> List[str]:
    """Remove Pigmint's T3 Code theme file and restore original settings.json keys."""
    cleaned: List[str] = []
    userdata_dir = _resolve_userdata_dir(paths)
    theme_path = userdata_dir / "themes" / _THEME_FILENAME
    if theme_path.is_file() and not theme_path.is_symlink():
        try:
            theme_path.unlink()
            cleaned.append(str(theme_path))
        except OSError:
            pass

    settings_path = userdata_dir / "settings.json"
    if not settings_path.is_file():
        return cleaned

    data = _read_settings_dict(settings_path)
    if data is None or data.get("defaultTheme") != "pigmint":
        return cleaned

    backup_keys = (
        t3code_backup.get("keys")
        if isinstance(t3code_backup, dict) and isinstance(t3code_backup.get("keys"), dict)
        else None
    )
    changed = False
    for key in _SETTINGS_KEYS:
        if backup_keys is not None and key in backup_keys and isinstance(backup_keys[key], dict):
            entry = backup_keys[key]
            if entry.get("present"):
                if data.get(key) != entry.get("value"):
                    data[key] = entry.get("value")
                    changed = True
            elif key in data:
                data.pop(key, None)
                changed = True
        elif key in data:
            data.pop(key, None)
            changed = True

    if changed:
        atomic_write_text(settings_path, json.dumps(data, indent=2) + "\n")
        cleaned.append(str(settings_path))

    return cleaned
