"""Google Antigravity App & CLI live theme target.

- Antigravity App (v2.42.0+): generates a validated global theme plugin at
  `~/.gemini/config/plugins/pigmint/` with paired Dark + Light presets
  (`themes/pigmint-dark.json` & `themes/pigmint-light.json`, both labeled "Pigmint").
  Antigravity App watches plugin files and reloads updates automatically.
- Antigravity CLI (`agy`): when `~/.gemini/antigravity-cli/` exists, writes
  `themes/pigmint.json` (live-watched by CLI sessions) and safely syncs
  `colorScheme` in `settings.json` with snapshot/restore support.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import Dict, List, Optional

from pigmint.oklab import (
    ensure_contrast,
    hex_to_rgb,
    mix_oklab,
    oklch_to_rgb,
    pick_on_color,
    rgb_to_hex,
    rgb_to_oklch,
)
from pigmint.palette import Palette, build_palette_from_colors
from pigmint.state import PigmintPaths
from pigmint.targets.base import TargetContext, TargetResult, atomic_write_text
from pigmint.templates import render_named_template

_PLUGIN_DIR_NAME = "pigmint"
_THEME_LABEL = "Pigmint"
_CLI_THEME_FILENAME = "pigmint.json"


def _resolve_gemini_dir(paths: PigmintPaths) -> Path:
    env_dir = os.environ.get("PIGMINT_ANTIGRAVITY_GEMINI_DIR")
    if env_dir:
        return Path(env_dir).expanduser()
    return paths.home / ".gemini"


def _plugin_dir(paths: PigmintPaths) -> Path:
    return _resolve_gemini_dir(paths) / "config" / "plugins" / _PLUGIN_DIR_NAME


def _cli_dir(paths: PigmintPaths) -> Path:
    return _resolve_gemini_dir(paths) / "antigravity-cli"


def _resolve_logo_source() -> Optional[Path]:
    pkg_root = Path(__file__).resolve().parent.parent
    for candidate in (pkg_root / "assets" / "pigmint.svg", pkg_root.parent / "favicon.svg"):
        if candidate.is_file():
            return candidate
    return None


def _ensure_dual_contrast(color: str, bg: str, card: str, min_ratio: float, is_dark: bool) -> str:
    """Ensure color satisfies min_ratio against both background and card surfaces."""
    out = ensure_contrast(color, bg, min_ratio=min_ratio, prefer_lighter=is_dark)
    out = ensure_contrast(out, card, min_ratio=min_ratio, prefer_lighter=is_dark)
    out = ensure_contrast(out, bg, min_ratio=min_ratio, prefer_lighter=is_dark)
    return out


def _surface_tone(base_hex: str, accent_hex: str, target_L: float, accent_blend: float = 0.0) -> str:
    """Place a surface hex at target OKLab lightness while preserving the wallpaper's backdrop hue."""
    _L, C, H = rgb_to_oklch(hex_to_rgb(base_hex))
    if C < 0.006 and accent_blend > 0.0:
        seed = mix_oklab(base_hex, accent_hex, accent_blend)
        _, C, H = rgb_to_oklch(hex_to_rgb(seed))
    return rgb_to_hex(oklch_to_rgb((max(0.05, min(0.99, target_L)), min(0.06, C), H)))


def _companion_palette(palette: Palette, target_mode: str) -> Palette:
    if palette.mode == target_mode:
        return palette
    return build_palette_from_colors(
        accent=palette.accent,
        background_seed=palette.background,
        mode=target_mode,
        extract_mode=palette.extract_mode,
        wallpaper=palette.wallpaper,
        surface_tint=palette.surface_tint,
        saturation=palette.saturation,
        hue_shift=palette.hue_shift,
        apply_hue_shift=False,
    )


def build_antigravity_theme_dict(palette: Palette, *, theme_id: Optional[str] = None) -> Dict[str, object]:
    """Build a validated Antigravity App `themes/<id>.json` dictionary."""
    is_dark = palette.mode == "dark"
    resolved_id = theme_id or f"pigmint-{palette.mode}"

    if is_dark:
        bg_L = max(0.225, min(0.265, rgb_to_oklch(hex_to_rgb(palette.background))[0] + 0.006))
        bg = _surface_tone(palette.background, palette.accent, bg_L, accent_blend=0.04)
        sidebar = _surface_tone(palette.sidebar_bg, palette.accent, bg_L - 0.020, accent_blend=0.04)
        sidebar_strong = _surface_tone(palette.panel_bg, palette.accent, bg_L - 0.032, accent_blend=0.04)
        card = _surface_tone(palette.card_bg, palette.accent, bg_L + 0.040, accent_blend=0.06)
        card_strong = _surface_tone(palette.dialog_bg, palette.accent, bg_L + 0.058, accent_blend=0.06)
        border_base = _surface_tone(palette.border, palette.accent, bg_L + 0.105, accent_blend=0.07)
    else:
        bg = palette.background
        sidebar = palette.sidebar_bg
        sidebar_strong = palette.panel_bg
        card = palette.card_bg
        card_strong = palette.lighter_background
        border_base = palette.border

    fg = _ensure_dual_contrast(palette.foreground, bg, card, min_ratio=7.0, is_dark=is_dark)
    primary = _ensure_dual_contrast(palette.accent, bg, card, min_ratio=3.2, is_dark=is_dark)
    primary_fg = pick_on_color(primary, min_ratio=4.5)
    code_fg = _ensure_dual_contrast(palette.secondary, bg, card, min_ratio=4.5, is_dark=is_dark)
    link = _ensure_dual_contrast(palette.accent, bg, card, min_ratio=4.5, is_dark=is_dark)
    success = _ensure_dual_contrast(palette.green, bg, card, min_ratio=4.5, is_dark=is_dark)
    warning = _ensure_dual_contrast(palette.yellow if is_dark else palette.orange, bg, card, min_ratio=4.5, is_dark=is_dark)
    error = _ensure_dual_contrast(palette.red, bg, card, min_ratio=4.5, is_dark=is_dark)

    comment = _ensure_dual_contrast(palette.muted, bg, card, min_ratio=3.4, is_dark=is_dark)
    punctuation = _ensure_dual_contrast(palette.dark_foreground, bg, card, min_ratio=4.5, is_dark=is_dark)
    syntax_red = _ensure_dual_contrast(palette.red, bg, card, min_ratio=4.5, is_dark=is_dark)
    syntax_green = _ensure_dual_contrast(palette.green, bg, card, min_ratio=4.5, is_dark=is_dark)
    syntax_yellow = _ensure_dual_contrast(palette.yellow, bg, card, min_ratio=4.5, is_dark=is_dark)
    syntax_orange = _ensure_dual_contrast(palette.orange, bg, card, min_ratio=4.5, is_dark=is_dark)
    syntax_blue = _ensure_dual_contrast(palette.blue, bg, card, min_ratio=4.5, is_dark=is_dark)
    syntax_magenta = _ensure_dual_contrast(palette.magenta, bg, card, min_ratio=4.5, is_dark=is_dark)
    syntax_cyan = _ensure_dual_contrast(palette.cyan, bg, card, min_ratio=4.5, is_dark=is_dark)

    return {
        "id": resolved_id,
        "label": _THEME_LABEL,
        "mode": palette.mode,
        "seeds": {
            "background": bg,
            "foreground": fg,
            "primary": primary,
            "primaryForeground": primary_fg,
            "codeForeground": code_fg,
            "sidebar": sidebar,
            "card": card,
            "homeGlow": f"{primary}33" if is_dark else f"{primary}24",
            "border": f"{border_base}88",
            "cardBorder": f"{border_base}aa",
            "link": link,
            "success": success,
            "warning": warning,
            "error": error,
            "sidebarStrong": sidebar_strong,
            "cardStrong": card_strong,
            "borderStrong": f"{border_base}cc",
            "cardBorderStrong": f"{border_base}ee",
        },
        "syntax": {
            "comment": comment,
            "punctuation": punctuation,
            "property": syntax_cyan,
            "deleted": syntax_red,
            "inserted": syntax_green,
            "tag": syntax_red,
            "constant": syntax_orange,
            "number": syntax_orange,
            "string": syntax_green,
            "attrName": syntax_yellow,
            "builtin": syntax_cyan,
            "operator": syntax_cyan,
            "variable": fg,
            "attrValue": syntax_green,
            "keyword": syntax_magenta,
            "function": syntax_blue,
            "className": syntax_yellow,
            "regex": syntax_cyan,
        },
    }


def build_antigravity_cli_theme_dict(palette: Palette) -> Dict[str, object]:
    """Build a native Antigravity CLI (`~/.gemini/antigravity-cli/themes/pigmint.json`) scheme."""
    is_dark = palette.mode == "dark"
    bg = palette.background
    fg = palette.foreground
    return {
        "name": _THEME_LABEL,
        "light": not is_dark,
        "paintScreen": False,
        "cursor": palette.cursor,
        "colors": {
            "bg": bg,
            "fg": fg,
            "accent": palette.accent,
            "border": palette.border,
            "userFg": palette.accent,
            "agentFg": palette.green,
            "addFg": palette.green,
            "addBg": mix_oklab(bg, palette.green, 0.16 if is_dark else 0.14),
            "addWordBg": mix_oklab(bg, palette.green, 0.30 if is_dark else 0.24),
            "removeFg": palette.red,
            "removeBg": mix_oklab(bg, palette.red, 0.16 if is_dark else 0.14),
            "removeWordBg": mix_oklab(bg, palette.red, 0.30 if is_dark else 0.24),
            "lineNumFg": palette.muted,
            "toolFg": palette.secondary,
            "taskFg": palette.blue,
            "errorFg": palette.red,
            "warningFg": palette.yellow if is_dark else palette.orange,
            "linkFg": palette.cyan,
            "mutedFg": palette.dark_foreground,
            "dimFg": palette.muted,
            "hoverBg": palette.card_bg,
            "searchBg": mix_oklab(bg, palette.yellow, 0.24 if is_dark else 0.22),
            "searchActiveBg": mix_oklab(bg, palette.accent, 0.36 if is_dark else 0.28),
        },
        "code": {
            "keyword": palette.magenta,
            "string": palette.green,
            "comment": palette.muted,
            "number": palette.orange,
            "type": palette.yellow,
            "func": palette.blue,
            "atom": palette.orange,
            "variable": fg,
            "builtin": palette.cyan,
            "operator": palette.cyan,
            "meta": palette.secondary,
            "property": palette.cyan,
            "tag": palette.red,
        },
    }


def _read_settings_dict(settings_path: Path) -> Optional[Dict[str, object]]:
    if not settings_path.exists():
        return {}
    if settings_path.is_symlink() and not settings_path.is_file():
        return None
    try:
        data = json.loads(settings_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return None
    return data if isinstance(data, dict) else None


def snapshot_antigravity(paths: PigmintPaths) -> Dict[str, object]:
    """Snapshot pre-Pigmint Antigravity CLI colorScheme before first apply."""
    settings_path = _cli_dir(paths) / "settings.json"
    if not settings_path.is_file():
        return {}
    data = _read_settings_dict(settings_path)
    if data is None or data.get("colorScheme") == _THEME_LABEL:
        return {}
    return {
        "cli_settings": {
            "present": "colorScheme" in data,
            "value": data.get("colorScheme"),
        }
    }


def apply_antigravity(ctx: TargetContext) -> TargetResult:
    """Install/update the Pigmint theme plugin for Antigravity App and CLI scheme when detected."""
    gemini_dir = _resolve_gemini_dir(ctx.paths)
    detected = gemini_dir.is_dir()

    if ctx.dry_run:
        msg = (
            f"Would update Antigravity theme plugin at {_plugin_dir(ctx.paths)}"
            if detected
            else "Would render antigravity-theme.json (Antigravity not detected)"
        )
        return TargetResult(name="antigravity", status="applied", message=msg)

    user_override = ctx.paths.user_templates_dir / "antigravity-theme.json.tpl"
    if user_override.is_file():
        active_rendered = render_named_template(
            "antigravity-theme.json.tpl",
            ctx.palette,
            user_templates_dir=ctx.paths.user_templates_dir,
        )
    else:
        active_rendered = json.dumps(build_antigravity_theme_dict(ctx.palette), indent=2) + "\n"

    files_written: List[str] = []
    state_file = ctx.paths.current_dir / "antigravity-theme.json"
    atomic_write_text(state_file, active_rendered)
    files_written.append(str(state_file))

    if not detected:
        return TargetResult(
            name="antigravity",
            status="applied",
            message="Rendered antigravity-theme.json (Antigravity not detected)",
            files_written=files_written,
        )

    # 1. Antigravity App global theme plugin (~/.gemini/config/plugins/pigmint/)
    pdir = _plugin_dir(ctx.paths)
    logo_src = _resolve_logo_source()
    manifest: Dict[str, object] = {
        "$schema": "https://antigravity.google/schemas/v1/plugin.json",
        "name": _PLUGIN_DIR_NAME,
        "displayName": _THEME_LABEL,
        "version": "1.0.0",
        "category": "themes",
        "description": "Dynamic wallpaper-derived Light and Dark themes synced automatically by Pigmint.",
        "author": {"name": _THEME_LABEL},
    }
    if logo_src is not None:
        logo_dst = pdir / "assets" / "logo.svg"
        logo_dst.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(logo_dst, logo_src.read_text(encoding="utf-8"))
        manifest["logo"] = "assets/logo.svg"
        files_written.append(str(logo_dst))

    manifest_path = pdir / "plugin.json"
    atomic_write_text(manifest_path, json.dumps(manifest, indent=2) + "\n")
    files_written.append(str(manifest_path))

    # Write paired dark + light presets so "Pigmint" stays available in both modes
    dark_pal = _companion_palette(ctx.palette, "dark")
    light_pal = _companion_palette(ctx.palette, "light")
    for mode_name, pal in (("dark", dark_pal), ("light", light_pal)):
        theme_path = pdir / "themes" / f"pigmint-{mode_name}.json"
        if pal is ctx.palette and user_override.is_file():
            content = active_rendered
        else:
            content = (
                json.dumps(
                    build_antigravity_theme_dict(pal, theme_id=f"pigmint-{mode_name}"),
                    indent=2,
                )
                + "\n"
            )
        atomic_write_text(theme_path, content)
        files_written.append(str(theme_path))

    notes = [f"Updated Antigravity App plugin ({ctx.palette.mode})"]

    # 2. Antigravity CLI theme (~/.gemini/antigravity-cli/themes/pigmint.json) when CLI exists
    cli_root = _cli_dir(ctx.paths)
    if cli_root.is_dir():
        cli_theme_path = cli_root / "themes" / _CLI_THEME_FILENAME
        cli_content = json.dumps(build_antigravity_cli_theme_dict(ctx.palette), indent=2) + "\n"
        atomic_write_text(cli_theme_path, cli_content)
        files_written.append(str(cli_theme_path))

        cli_settings = cli_root / "settings.json"
        data = _read_settings_dict(cli_settings)
        if data is None:
            notes.append("CLI theme written (skipped malformed settings.json)")
        else:
            if data.get("colorScheme") != _THEME_LABEL:
                data["colorScheme"] = _THEME_LABEL
                atomic_write_text(cli_settings, json.dumps(data, indent=2) + "\n")
                files_written.append(str(cli_settings))
            notes.append("synced CLI theme")

    return TargetResult(
        name="antigravity",
        status="applied",
        message="; ".join(notes),
        files_written=files_written,
    )


def cleanup_antigravity(
    paths: PigmintPaths,
    agy_backup: Optional[Dict[str, object]] = None,
) -> List[str]:
    """Remove Pigmint's Antigravity App plugin and CLI theme, restoring CLI colorScheme."""
    cleaned: List[str] = []

    pdir = _plugin_dir(paths)
    if pdir.is_dir() and not pdir.is_symlink():
        shutil.rmtree(pdir, ignore_errors=True)
        cleaned.append(str(pdir))

    cli_root = _cli_dir(paths)
    cli_theme_path = cli_root / "themes" / _CLI_THEME_FILENAME
    if cli_theme_path.is_file() and not cli_theme_path.is_symlink():
        try:
            cli_theme_path.unlink()
            cleaned.append(str(cli_theme_path))
        except OSError:
            pass

    cli_settings = cli_root / "settings.json"
    if cli_settings.is_file():
        data = _read_settings_dict(cli_settings)
        if data is not None and data.get("colorScheme") == _THEME_LABEL:
            saved = (
                agy_backup.get("cli_settings")
                if isinstance(agy_backup, dict) and isinstance(agy_backup.get("cli_settings"), dict)
                else None
            )
            changed = False
            if saved is not None and saved.get("present"):
                if data.get("colorScheme") != saved.get("value"):
                    data["colorScheme"] = saved.get("value")
                    changed = True
            elif "colorScheme" in data:
                data.pop("colorScheme", None)
                changed = True
            if changed:
                atomic_write_text(cli_settings, json.dumps(data, indent=2) + "\n")
                cleaned.append(str(cli_settings))

    return cleaned
