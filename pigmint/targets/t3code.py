"""T3 Code live theme target (~/.t3/userdata/themes/pigmint.json + settings.json)."""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

from pigmint.oklab import hex_to_rgb, mix_oklab, oklch_to_rgb, pick_on_color, rgb_to_hex, rgb_to_oklch
from pigmint.palette import Palette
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


def _surface_tone(base_hex: str, accent_hex: str, target_L: float, accent_blend: float = 0.0, min_chroma: float = 0.0) -> str:
    """Place a surface hex at target OKLab lightness while preserving the wallpaper's backdrop hue.

    Never mix a complementary accent (e.g. orange sunset on a blue twilight sky) into an
    already-chromatic backdrop, because OKLab linear mixing cancels chroma toward gray and
    can flip the surface hue from blue to muddy brown. Only fall back to accent hue when
    the wallpaper backdrop itself is near-achromatic (e.g. monochrome/grayscale wallpaper).
    """
    _L, C, H = rgb_to_oklch(hex_to_rgb(base_hex))
    if C < 0.006:
        seed = mix_oklab(base_hex, accent_hex, accent_blend) if accent_blend > 0.0 else base_hex
        _, C, H = rgb_to_oklch(hex_to_rgb(seed))
        if C < min_chroma:
            _, C_acc, H_acc = rgb_to_oklch(hex_to_rgb(accent_hex))
            if C_acc >= 0.02:
                C = min(min_chroma, C_acc * 0.30)
                H = H_acc
    elif C < min_chroma:
        C = min_chroma
    return rgb_to_hex(oklch_to_rgb((max(0.05, min(0.99, target_L)), min(0.06, C), H)))


def build_t3code_theme_dict(palette: Palette) -> Dict[str, object]:
    """Build a T3 Code v1 environment theme calibrated to T3 Code's surface hierarchy.

    T3 Code's built-in colored dark themes (T3 Chat, Grove, Ocean, Ember, Iris) use
    readable elevated surfaces (canvas L≈0.23, surface L≈0.27, controls L≈0.31) rather
    than near-black terminal backgrounds. We calibrate dark mode to that hierarchy so
    themes stay vibrant and legible, and populate `variants[opposite_mode]` with the
    active palette so switching Dark <-> Light updates running T3 Code instances live
    via its themes/ directory watcher without needing a server restart.
    """
    is_dark = palette.mode == "dark"
    tint_scale = max(0.25, min(1.0, 0.35 + palette.surface_tint * 0.65))

    if is_dark:
        bg_L, bg_C, _ = rgb_to_oklch(hex_to_rgb(palette.background))
        bg_L = max(0.215, min(0.290, bg_L + 0.005))
        min_c = max(bg_C, 0.018 * tint_scale) if bg_C >= 0.006 else 0.0
        canvas = _surface_tone(palette.background, palette.accent, bg_L, accent_blend=0.04 * tint_scale, min_chroma=min_c)
        chrome = _surface_tone(palette.panel_bg, palette.accent, bg_L - 0.012, accent_blend=0.04 * tint_scale, min_chroma=min_c)
        toolbar = _surface_tone(palette.header_bg, palette.accent, bg_L + 0.006, accent_blend=0.05 * tint_scale, min_chroma=min_c)
        surface = _surface_tone(palette.card_bg, palette.accent, bg_L + 0.038, accent_blend=0.06 * tint_scale, min_chroma=min_c)
        surface_raised = _surface_tone(palette.card_bg, palette.accent, bg_L + 0.056, accent_blend=0.07 * tint_scale, min_chroma=min_c)
        surface_overlay = _surface_tone(palette.dialog_bg, palette.accent, bg_L + 0.046, accent_blend=0.06 * tint_scale, min_chroma=min_c)
        control = _surface_tone(palette.card_bg, palette.accent, bg_L + 0.076, accent_blend=0.08 * tint_scale, min_chroma=min_c)
        control_hover = mix_oklab(control, palette.accent, 0.20)
        muted_bg = _surface_tone(palette.lighter_background, palette.accent, bg_L + 0.090, accent_blend=0.07 * tint_scale, min_chroma=min_c)
        border = _surface_tone(palette.border, palette.accent, bg_L + 0.102, accent_blend=0.07 * tint_scale, min_chroma=min_c)
        input_bg = _surface_tone(palette.view_bg, palette.accent, bg_L + 0.034, accent_blend=0.06 * tint_scale, min_chroma=min_c)
        code_bg = _surface_tone(palette.background, palette.accent, bg_L - 0.016, accent_blend=0.03 * tint_scale, min_chroma=min_c)
        sidebar = _surface_tone(palette.sidebar_bg, palette.accent, bg_L - 0.020, accent_blend=0.05 * tint_scale, min_chroma=min_c)
        sidebar_ctrl = _surface_tone(palette.sidebar_bg, palette.accent, bg_L + 0.024, accent_blend=0.09 * tint_scale, min_chroma=min_c)
        sidebar_hover = mix_oklab(sidebar, palette.accent, 0.14)
        sidebar_active = mix_oklab(sidebar, palette.accent, 0.22)
        sidebar_selected = mix_oklab(sidebar, palette.accent, 0.28)
        accent_surface = mix_oklab(surface_raised, palette.accent, 0.24)
        message_surface = _surface_tone(palette.card_bg, palette.accent, bg_L + 0.044, accent_blend=0.07 * tint_scale, min_chroma=min_c)
        error_surface = mix_oklab(surface, palette.red, 0.22)
        warning_surface = mix_oklab(surface, palette.orange, 0.22)
        update_surface = mix_oklab(surface, palette.blue, 0.22)
        term_scroll = _surface_tone(palette.border, palette.accent, bg_L + 0.075, accent_blend=0.06 * tint_scale)
        term_scroll_hover = _surface_tone(palette.border, palette.accent, bg_L + 0.145, accent_blend=0.08 * tint_scale)
        search_bg = mix_oklab(surface, palette.yellow, 0.42)
        search_active_bg = palette.yellow
    else:
        canvas = palette.background
        chrome = palette.panel_bg
        toolbar = palette.header_bg
        surface = palette.card_bg
        surface_raised = palette.lighter_background
        surface_overlay = palette.dialog_bg
        control = mix_oklab(palette.panel_bg, palette.accent, 0.07)
        control_hover = mix_oklab(palette.panel_bg, palette.accent, 0.15)
        muted_bg = palette.dark_background
        border = palette.border
        input_bg = palette.view_bg
        code_bg = palette.dark_background
        sidebar = palette.sidebar_bg
        sidebar_ctrl = palette.card_bg
        sidebar_hover = mix_oklab(palette.sidebar_bg, palette.accent, 0.11)
        sidebar_active = mix_oklab(palette.sidebar_bg, palette.accent, 0.18)
        sidebar_selected = mix_oklab(palette.sidebar_bg, palette.accent, 0.24)
        accent_surface = mix_oklab(palette.background, palette.accent, 0.18)
        message_surface = palette.card_bg
        error_surface = mix_oklab(palette.background, palette.red, 0.14)
        warning_surface = mix_oklab(palette.background, palette.orange, 0.14)
        update_surface = mix_oklab(palette.background, palette.blue, 0.14)
        term_scroll = palette.border
        term_scroll_hover = mix_oklab(palette.border, palette.foreground, 0.22)
        search_bg = mix_oklab(palette.background, palette.yellow, 0.35)
        search_active_bg = palette.yellow

    colors: Dict[str, str] = {
        "canvas": canvas,
        "chrome": chrome,
        "toolbar": toolbar,
        "toolbarForeground": palette.foreground,
        "toolbarBorder": border,
        "toolbarControl": control,
        "toolbarControlForeground": palette.foreground,
        "toolbarControlHover": control_hover,
        "surface": surface,
        "surfaceRaised": surface_raised,
        "surfaceOverlay": surface_overlay,
        "text": palette.foreground,
        "textMuted": palette.dark_foreground,
        "border": border,
        "input": input_bg,
        "focus": palette.accent,
        "accent": palette.accent,
        "accentForeground": palette.on_accent,
        "secondary": control,
        "secondaryForeground": palette.foreground,
        "muted": muted_bg,
        "mutedForeground": palette.dark_foreground,
        "placeholder": palette.muted,
        "secondaryLabel": palette.dark_foreground,
        "iconMuted": palette.muted,
        "error": palette.red,
        "errorForeground": palette.bright_red if is_dark else palette.red,
        "errorSurface": error_surface,
        "warning": palette.orange,
        "warningForeground": palette.bright_yellow if is_dark else palette.orange,
        "warningSurface": warning_surface,
        "update": palette.blue,
        "updateForeground": palette.bright_blue if is_dark else palette.blue,
        "updateSurface": update_surface,
        "accentSurface": accent_surface,
        "accentSurfaceForeground": palette.foreground,
        "messageSurface": message_surface,
        "messageForeground": palette.foreground,
        "messageAction": palette.accent,
        "messageActionForeground": palette.on_accent,
        "messageActionHover": palette.accent_hover,
        "codeBackground": code_bg,
        "codeForeground": palette.foreground,
        "searchMatchBackground": search_bg,
        "searchMatchForeground": pick_on_color(search_bg, min_ratio=4.5),
        "searchMatchActiveBackground": search_active_bg,
        "searchMatchActiveForeground": pick_on_color(search_active_bg, min_ratio=4.5),
        "sidebar": sidebar,
        "sidebarForeground": palette.foreground,
        "sidebarMutedForeground": palette.dark_foreground,
        "sidebarControlSurface": sidebar_ctrl,
        "sidebarRowHover": sidebar_hover,
        "sidebarRowActive": sidebar_active,
        "sidebarRowSelected": sidebar_selected,
        "sidebarBorder": border,
        "terminalBackground": canvas,
        "terminalForeground": palette.foreground,
        "terminalCursor": palette.cursor,
        "terminalSelection": mix_oklab(canvas, palette.accent, 0.28 if is_dark else 0.22),
        "terminalScrollbar": term_scroll,
        "terminalScrollbarHover": term_scroll_hover,
    }

    opposite_mode = "light" if is_dark else "dark"
    return {
        "version": 1,
        "name": "Pigmint",
        "appearance": palette.mode,
        "canvas": canvas,
        "accent": palette.accent,
        "colors": colors,
        "variants": {
            opposite_mode: dict(colors),
        },
    }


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

    user_override = ctx.paths.user_templates_dir / "t3code-theme.json.tpl"
    if user_override.is_file():
        rendered = render_named_template(
            "t3code-theme.json.tpl",
            ctx.palette,
            user_templates_dir=ctx.paths.user_templates_dir,
        )
    else:
        rendered = json.dumps(build_t3code_theme_dict(ctx.palette), indent=2) + "\n"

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
