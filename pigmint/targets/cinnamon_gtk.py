"""Cinnamon shell, GTK3, GTK4, libadwaita/libadapta, GTK2, and Metacity theme generator."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from PIL import Image

from pigmint.oklab import (
    RGB,
    hex_to_rgb,
    mix_oklab,
    oklch_to_rgb,
    rgb_to_hex,
    rgb_to_oklch,
)
from pigmint.palette import Palette
from pigmint.state import PigmintPaths
from pigmint.targets.base import TargetContext, TargetResult, atomic_write_text, upsert_marked_block

_CSS_COLOR_RE = re.compile(
    r"((?<!url\()(?<!id=\")(?<!href=\")#[0-9a-fA-F]{6}\b|(?<!url\()(?<!id=\")(?<!href=\")#[0-9a-fA-F]{3}\b"
    r"|rgba?\(\s*\d+\s*,\s*\d+\s*,\s*\d+(?:\s*,\s*[0-9.]+)?\s*\))"
)
_GENERATED_THEME_RE = re.compile(r"^Pigmint-\d+$")
_GTK_DARK_REL_PATHS = frozenset({"gtk-3.0/gtk-dark.css", "gtk-4.0/gtk-dark.css"})
_GTK_SETTINGS_SUBPATHS = ("gtk-3.0/settings.ini", "gtk-4.0/settings.ini")
_PREFER_DARK_KEY = "gtk-application-prefer-dark-theme"
_INI_SECTION_RE = re.compile(r"^\s*\[([^\]]+)\]\s*$")
_INI_KV_RE = re.compile(r"^(\s*)([A-Za-z0-9_.-]+)(\s*=\s*)(.*)$")

_MINT_GREEN_BASE_L = 0.725
_THEME_CACHE_VERSION = "v5"
_MAX_CACHED_THEMES = 8
_EXCLUDED_CACHE_FILES = frozenset({"index.theme"})


def _cache_root(ctx: TargetContext) -> Path:
    return getattr(ctx.paths, "cache_dir", None) or (ctx.paths.home / ".cache" / "pigmint")


def _theme_cache_key(base_dir: Path, base_mtime_ns: int, palette: Palette) -> str:
    payload = "\x00".join(
        (
            _THEME_CACHE_VERSION,
            str(base_dir),
            str(base_mtime_ns),
            palette.mode,
            palette.accent,
            palette.background,
            palette.foreground,
            str(palette.surface_tint),
            palette.panel_bg,
            palette.sidebar_bg,
            palette.header_bg,
            palette.view_bg,
            palette.card_bg,
            palette.dialog_bg,
            palette.border,
            palette.accent_hover,
            palette.accent_active,
            palette.on_accent,
            palette.dark_foreground,
            palette.lighter_background,
        )
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _materialize_tree(
    src_root: Path,
    dst_root: Path,
    *,
    exclude_names: frozenset[str] = frozenset(),
    hardlink: bool = True,
) -> None:
    """Copy or hardlink a directory tree preserving symlinks."""
    dst_root.mkdir(parents=True, exist_ok=True)
    for root, dirnames, filenames in os.walk(src_root, followlinks=False):
        root_path = Path(root)
        rel_root = root_path.relative_to(src_root)
        out_dir = dst_root if rel_root == Path(".") else dst_root / rel_root
        out_dir.mkdir(parents=True, exist_ok=True)
        for dname in dirnames:
            src_d = root_path / dname
            dst_d = out_dir / dname
            if src_d.is_symlink():
                os.symlink(os.readlink(src_d), dst_d)
            else:
                dst_d.mkdir(parents=True, exist_ok=True)
        for fname in filenames:
            if rel_root == Path(".") and fname in exclude_names:
                continue
            src_f = root_path / fname
            dst_f = out_dir / fname
            if src_f.is_symlink():
                os.symlink(os.readlink(src_f), dst_f)
            elif hardlink:
                try:
                    os.link(src_f, dst_f)
                except OSError:
                    shutil.copy2(src_f, dst_f)
            else:
                shutil.copy2(src_f, dst_f)


def _evict_lru_cache(cache_dir: Path, max_entries: int, keep_name: Optional[str] = None) -> None:
    entries: List[Tuple[int, str, Path]] = []
    for entry in cache_dir.iterdir():
        if entry.name.startswith(".") or not entry.is_dir() or entry.is_symlink():
            continue
        try:
            mtime_ns = entry.stat().st_mtime_ns
        except OSError:
            continue
        entries.append((mtime_ns, entry.name, entry))
    if len(entries) <= max_entries:
        return
    entries.sort(key=lambda item: (item[0], item[1]))
    excess = len(entries) - max_entries
    for _mtime, name, path in entries:
        if excess <= 0:
            break
        if keep_name is not None and name == keep_name:
            continue
        shutil.rmtree(path, ignore_errors=True)
        excess -= 1


def _save_tree_to_cache(
    src_dir: Path,
    cache_dir: Path,
    cache_key: str,
    *,
    exclude_names: frozenset[str],
    max_entries: int,
) -> None:
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        entry_dir = cache_dir / cache_key
        if entry_dir.is_dir():
            os.utime(entry_dir, None)
        else:
            tmp_dir = cache_dir / f".{cache_key}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp"
            try:
                _materialize_tree(src_dir, tmp_dir, exclude_names=exclude_names, hardlink=True)
                try:
                    tmp_dir.replace(entry_dir)
                except OSError:
                    shutil.rmtree(tmp_dir, ignore_errors=True)
            except Exception:
                shutil.rmtree(tmp_dir, ignore_errors=True)
                raise
        _evict_lru_cache(cache_dir, max_entries=max_entries, keep_name=cache_key)
    except OSError:
        pass


def _remap_rgb_token(
    rgb: RGB,
    alpha: float,
    palette: Palette,
    acc_lch: Tuple[float, float, float],
    bg_lch: Tuple[float, float, float],
) -> RGB:
    """Remap a single opaque/near-opaque Mint-Y color into Pigmint's perceptual palette."""
    if alpha < 0.70:
        # Leave translucent shadows, ripples, and scrims untouched
        return rgb

    L, C, H = rgb_to_oklch(rgb)
    L_acc, C_acc, H_acc = acc_lch
    L_bg, _, H_bg = bg_lch

    # 1. Mint-Y green accent band (OKLCH hue ~115..170 deg with noticeable chroma)
    if 112.0 <= H <= 172.0 and C >= 0.04:
        delta_L = L - _MINT_GREEN_BASE_L
        new_L = max(0.22, min(0.86, L_acc + delta_L * 0.55))
        new_L = min(new_L, L_acc + 0.07)
        scaled_C = C_acc * (0.85 + 0.18 * min(1.15, C / 0.13))
        new_C = min(0.26, scaled_C) if C_acc < 0.03 else max(0.03, min(0.26, scaled_C))
        return oklch_to_rgb((new_L, new_C, H_acc))

    # 2. Neutral grays (surfaces, panels, borders, text): align lightness and tint hue
    if C <= 0.028:
        new_L = L
        if palette.mode == "dark":
            shift = max(-0.18, min(0.12, L_bg - 0.305))
            if 0.15 <= L <= 0.44:
                w = 1.0
            elif 0.05 < L < 0.15:
                w = (L - 0.05) / 0.10
            elif 0.44 < L < 0.66:
                w = (0.66 - L) / 0.22
            else:
                w = 0.0
            new_L = max(0.06, min(0.98, L + shift * w))
        else:
            shift = max(-0.12, min(0.05, L_bg - 0.965))
            if 0.72 < L <= 0.995:
                w = min(1.0, (L - 0.72) / 0.14)
            else:
                w = 0.0
            new_L = max(0.06, min(0.995, L + shift * w))

        if palette.surface_tint > 0.01 and bg_lch[1] >= 0.005:
            tint_chroma = min(0.054, max(bg_lch[1], palette.surface_tint * 0.032))
            if palette.mode == "light":
                tint_chroma *= 0.60
            if new_L > 0.94 or new_L < 0.07:
                tint_chroma *= 0.45
            new_C = max(C, tint_chroma)
            new_H = H_bg
        else:
            new_C = C
            new_H = H

        if abs(new_L - L) > 1e-4 or new_C != C:
            return oklch_to_rgb((new_L, new_C, new_H))

    return rgb


def remap_css_colors(
    text: str,
    palette: Palette,
    cache: Dict[str, RGB],
    *,
    acc_lch: Optional[Tuple[float, float, float]] = None,
    bg_lch: Optional[Tuple[float, float, float]] = None,
) -> str:
    """Remap hex and rgb()/rgba() tokens in CSS/XML/GTKRC text perceptually."""
    if "#" not in text and "rgb" not in text:
        return text
    if acc_lch is None:
        acc_lch = rgb_to_oklch(hex_to_rgb(palette.accent))
    if bg_lch is None:
        bg_lch = rgb_to_oklch(hex_to_rgb(palette.background))

    def _replace(match: re.Match[str]) -> str:
        token = match.group(0)
        if token.startswith("#"):
            digits = token[1:]
            if len(digits) == 3:
                rgb = (int(digits[0] * 2, 16), int(digits[1] * 2, 16), int(digits[2] * 2, 16))
            else:
                rgb = (int(digits[0:2], 16), int(digits[2:4], 16), int(digits[4:6], 16))
            cache_key = f"#{rgb[0]:02x}{rgb[1]:02x}{rgb[2]:02x}"
            if cache_key not in cache:
                cache[cache_key] = _remap_rgb_token(rgb, 1.0, palette, acc_lch, bg_lch)
            return rgb_to_hex(cache[cache_key])

        # rgb(...) / rgba(...)
        inner = token[token.find("(") + 1 : -1]
        parts = [p.strip() for p in inner.split(",")]
        if len(parts) < 3:
            return token
        try:
            r, g, b = int(float(parts[0])), int(float(parts[1])), int(float(parts[2]))
            alpha = float(parts[3]) if len(parts) == 4 else 1.0
        except ValueError:
            return token

        if alpha < 0.70:
            return token

        cache_key = f"{r},{g},{b}"
        if cache_key not in cache:
            cache[cache_key] = _remap_rgb_token((r, g, b), alpha, palette, acc_lch, bg_lch)
        nr, ng, nb = cache[cache_key]
        if len(parts) == 4:
            return f"rgba({nr}, {ng}, {nb}, {parts[3]})"
        return f"rgb({nr}, {ng}, {nb})"

    return _CSS_COLOR_RE.sub(_replace, text)


def remap_png_accent(
    src_path: Path,
    dst_path: Path,
    palette: Palette,
    cache: Dict[RGB, RGB],
    *,
    acc_lch: Optional[Tuple[float, float, float]] = None,
    bg_lch: Optional[Tuple[float, float, float]] = None,
    lock: Optional[threading.Lock] = None,
) -> None:
    """Recolor green Mint-Y accent pixels in PNG assets using C-level quantization and exact alpha."""
    if acc_lch is None:
        acc_lch = rgb_to_oklch(hex_to_rgb(palette.accent))
    if bg_lch is None:
        bg_lch = rgb_to_oklch(hex_to_rgb(palette.background))
    tint_neutrals = palette.surface_tint > 0.01
    shift_neutrals = (
        (palette.mode == "dark" and abs(bg_lch[0] - 0.305) > 0.015)
        or (palette.mode == "light" and abs(bg_lch[0] - 0.965) > 0.015)
    )
    process_neutrals = tint_neutrals or shift_neutrals

    with Image.open(src_path) as im:
        rgba = im.convert("RGBA")
        alpha = rgba.getchannel("A")
        q = rgba.convert("RGB").quantize(
            colors=256,
            method=getattr(Image, "Quantize", Image).FASTOCTREE,
            dither=getattr(Image, "Dither", Image).NONE,
        )
        pal = q.getpalette()
        hist = q.histogram()

        dst_path.parent.mkdir(parents=True, exist_ok=True)
        if not pal:
            if src_path != dst_path:
                shutil.copy2(src_path, dst_path)
            return

        num_entries = len(pal) // 3
        hist_len = len(hist)
        candidate_keys: List[RGB] = []
        seen_keys: Set[RGB] = set()
        for idx in range(num_entries):
            if idx < hist_len and hist[idx] == 0:
                continue
            off = idx * 3
            r, g, b = pal[off], pal[off + 1], pal[off + 2]
            if not process_neutrals and r == g == b:
                continue
            key = (r, g, b)
            if key not in seen_keys:
                seen_keys.add(key)
                candidate_keys.append(key)

        if lock is not None:
            with lock:
                resolved = {k: cache[k] for k in candidate_keys if k in cache}
        else:
            resolved = {k: cache[k] for k in candidate_keys if k in cache}

        computed: Dict[RGB, RGB] = {}
        for key in candidate_keys:
            if key in resolved:
                continue
            mapped = _remap_rgb_token(key, 1.0, palette, acc_lch, bg_lch)
            resolved[key] = mapped
            computed[key] = mapped

        if computed:
            if lock is not None:
                with lock:
                    cache.update(computed)
            else:
                cache.update(computed)

        new_pal = list(pal)
        changed = False
        for idx in range(num_entries):
            if idx < hist_len and hist[idx] == 0:
                continue
            off = idx * 3
            r, g, b = pal[off], pal[off + 1], pal[off + 2]
            if not process_neutrals and r == g == b:
                continue
            key = (r, g, b)
            mapped = resolved[key]
            if mapped != key:
                new_pal[off], new_pal[off + 1], new_pal[off + 2] = mapped
                changed = True

        if changed:
            q.putpalette(new_pal)
            out = q.convert("RGB")
            out.putalpha(alpha)
            out.save(dst_path, format="PNG", compress_level=1)
        elif src_path != dst_path:
            shutil.copy2(src_path, dst_path)


def _cinnamon_override_css(palette: Palette) -> str:
    panel_alpha = "0.94" if palette.mode == "dark" else "0.96"
    r, g, b = hex_to_rgb(palette.panel_bg)
    hover_bg = mix_oklab(palette.dialog_bg, palette.accent, 0.16)
    return f"""
/* Pigmint Cinnamon semantic unification */
stage {{
    color: {palette.foreground};
}}
.panel-top, .panel-bottom, .panel-left, .panel-right {{
    background-color: rgba({r}, {g}, {b}, {panel_alpha});
    color: {palette.foreground};
    border-color: {palette.border};
}}
.applet-box, .panel-button {{
    color: {palette.foreground};
}}
.applet-box:hover, .panel-button:hover {{
    background-color: {mix_oklab(palette.panel_bg, palette.accent, 0.14)};
    color: {palette.foreground};
}}
.applet-label {{
    color: {palette.foreground};
}}
.window-list-item-box,
.grouped-window-list-item-box {{
    color: {palette.foreground};
}}
.window-list-item-box:checked,
.window-list-item-box:focus,
.grouped-window-list-item-box:checked,
.grouped-window-list-item-box:focus {{
    background-color: {mix_oklab(palette.panel_bg, palette.accent, 0.24)};
    box-shadow: inset 0 -2px 0 0 {palette.accent};
    color: {palette.foreground};
}}
.window-list-item-box:hover,
.grouped-window-list-item-box:hover {{
    background-color: {mix_oklab(palette.panel_bg, palette.accent, 0.14)};
}}
.menu-background, .popup-menu-boxpointer, .popup-menu {{
    background-color: {palette.dialog_bg};
    color: {palette.foreground};
    border-color: {palette.border};
}}
.menu-favorites-box, .menu-categories-box, .menu-applications-inner-box {{
    background-color: {palette.panel_bg};
    color: {palette.foreground};
}}
.menu-selected-app-box {{
    background-color: {palette.panel_bg};
    color: {palette.foreground};
    border-color: {palette.border};
}}
.popup-menu-item,
.menu-category-button,
.menu-application-button {{
    color: {palette.foreground};
}}
.popup-menu-item:hover,
.menu-category-button:hover,
.menu-application-button:hover {{
    background-color: {hover_bg};
    color: {palette.foreground};
}}
.menu-category-button-selected,
.menu-application-button-selected,
.popup-menu-item:active {{
    background-color: {palette.accent};
    color: {palette.on_accent};
}}
#menu-search-entry, .run-dialog-entry {{
    background-color: {palette.view_bg};
    color: {palette.foreground};
    border-color: {palette.accent};
    selection-background-color: {palette.accent};
    selected-color: {palette.on_accent};
}}
.calendar {{
    background-color: {palette.dialog_bg};
    color: {palette.foreground};
    border-color: {palette.border};
}}
.calendar-day-base {{
    color: {palette.foreground};
}}
.calendar-day-base:hover {{
    background-color: {hover_bg};
    color: {palette.foreground};
}}
.calendar-day-base:active,
.calendar-today {{
    background-color: {palette.accent};
    color: {palette.on_accent};
}}
.switcher-list, .workspace-osd, .dialog, .notification, .osd-window, .modal-dialog {{
    background-color: {palette.dialog_bg};
    color: {palette.foreground};
    border-color: {palette.border};
}}
.toggle-switch-us:checked, .toggle-switch-intl:checked {{
    background-color: {palette.accent};
}}
"""


def _gtk3_override_css(palette: Palette) -> str:
    hover_bg = mix_oklab(palette.card_bg, palette.accent, 0.14)
    focus_border = mix_oklab(palette.border, palette.accent, 0.42)
    return f"""
/* Pigmint GTK3 semantic unification */
@define-color theme_bg_color {palette.window_bg};
@define-color theme_fg_color {palette.foreground};
@define-color theme_base_color {palette.view_bg};
@define-color theme_text_color {palette.foreground};
@define-color theme_selected_bg_color {palette.accent};
@define-color theme_selected_fg_color {palette.on_accent};
@define-color selected_bg_color {palette.accent};
@define-color selected_fg_color {palette.on_accent};
@define-color accent_color {palette.accent};
@define-color accent_bg_color {palette.accent};
@define-color accent_fg_color {palette.on_accent};
@define-color borders {palette.border};
@define-color wm_bg {palette.header_bg};
@define-color wm_bg_unfocused {palette.panel_bg};
@define-color wm_title {palette.foreground};
@define-color wm_title_unfocused {palette.dark_foreground};
@define-color wm_border {focus_border};
@define-color wm_border_unfocused {palette.border};
@define-color wm_highlight {palette.lighter_background};
@define-color wm_icon_close_bg {palette.on_accent};

window.background:not(.nemo-desktop-window):not(.popup),
dialog.background {{
    background-color: {palette.window_bg};
    color: {palette.foreground};
}}
headerbar, .titlebar {{
    background-image: none;
    background-color: {palette.header_bg};
    color: {palette.foreground};
    border-color: {palette.border};
}}
headerbar .title, .titlebar .title {{
    color: {palette.foreground};
}}
headerbar .subtitle, .titlebar .subtitle {{
    color: {palette.dark_foreground};
}}
headerbar button, .titlebar button {{
    background-image: none;
    background-color: {palette.card_bg};
    color: {palette.foreground};
    border-color: {palette.border};
}}
headerbar button:hover, .titlebar button:hover {{
    background-color: {hover_bg};
}}
headerbar entry {{
    background-color: {palette.view_bg};
    color: {palette.foreground};
    border-color: {palette.border};
}}
toolbar, menubar, statusbar {{
    background-image: none;
    background-color: {palette.panel_bg};
    color: {palette.foreground};
    border-color: {palette.border};
}}
menu, popover.background {{
    background-color: {palette.dialog_bg};
    color: {palette.foreground};
    border-color: {palette.border};
}}
menuitem {{
    color: {palette.foreground};
}}
menuitem:hover {{
    background-color: {palette.accent};
    color: {palette.on_accent};
}}
notebook > header {{
    background-color: {palette.panel_bg};
    border-color: {palette.border};
}}
notebook > header tab {{
    color: {palette.dark_foreground};
}}
notebook > header tab:checked {{
    color: {palette.foreground};
    border-color: {palette.accent};
}}
entry, spinbutton {{
    background-image: none;
    background-color: {palette.view_bg};
    color: {palette.foreground};
    border-color: {palette.border};
}}
button:not(.suggested-action):not(.destructive-action):not(.flat):not(:checked) {{
    background-image: none;
    background-color: {palette.card_bg};
    color: {palette.foreground};
    border-color: {palette.border};
}}
button:not(.suggested-action):not(.destructive-action):not(.flat):not(:checked):hover {{
    background-color: {hover_bg};
}}
.nemo-window:not(.nemo-desktop-window) .sidebar,
placessidebar,
.sidebar {{
    background-color: {palette.sidebar_bg};
    color: {palette.foreground};
}}
.nemo-window:not(.nemo-desktop-window) .view,
.nemo-window:not(.nemo-desktop-window) iconview,
treeview.view {{
    background-color: {palette.view_bg};
    color: {palette.foreground};
}}
/* Keep nemo-desktop transparent so Cinnamon's desktop wallpaper is never covered */
window.nemo-desktop-window,
.nemo-desktop-window,
.nemo-desktop-window.background,
.nemo-desktop-window .view,
.nemo-desktop-window .nemo-desktop,
.nemo-desktop.nemo-canvas-item {{
    background-color: transparent;
    background-image: none;
}}
selection, *:selected, row:selected, .view:selected, iconview:selected {{
    background-color: {palette.accent};
    color: {palette.on_accent};
}}
button.suggested-action,
button.suggested-action:hover,
button.suggested-action:active {{
    background-image: none;
    background-color: {palette.accent};
    color: {palette.on_accent};
    border-color: {palette.accent_active};
}}
button.suggested-action:hover {{
    background-color: {palette.accent_hover};
}}
scale highlight,
progressbar progress {{
    background-image: none;
    background-color: {palette.accent};
    border-color: {palette.accent};
}}
entry:focus, textview:focus {{
    border-color: {palette.accent};
}}
"""


def _gtk4_override_css(palette: Palette) -> str:
    return f"""
/* Pigmint GTK4 / Libadwaita / Libadapta semantic unification */
@define-color accent_bg_color {palette.accent};
@define-color accent_fg_color {palette.on_accent};
@define-color accent_color {palette.accent};
@define-color window_bg_color {palette.window_bg};
@define-color window_fg_color {palette.foreground};
@define-color view_bg_color {palette.view_bg};
@define-color view_fg_color {palette.foreground};
@define-color headerbar_bg_color {palette.header_bg};
@define-color headerbar_fg_color {palette.foreground};
@define-color headerbar_backdrop_color {palette.panel_bg};
@define-color sidebar_bg_color {palette.sidebar_bg};
@define-color sidebar_fg_color {palette.foreground};
@define-color sidebar_backdrop_color {palette.panel_bg};
@define-color card_bg_color {palette.card_bg};
@define-color card_fg_color {palette.foreground};
@define-color dialog_bg_color {palette.dialog_bg};
@define-color dialog_fg_color {palette.foreground};
@define-color popover_bg_color {palette.dialog_bg};
@define-color popover_fg_color {palette.foreground};
"""


def _create_fallback_theme(stage_dir: Path, palette: Palette) -> None:
    """Create a complete lightweight Mint-compatible theme when /usr/share/themes/Mint-Y is absent."""
    (stage_dir / "cinnamon").mkdir(parents=True, exist_ok=True)
    (stage_dir / "gtk-3.0").mkdir(parents=True, exist_ok=True)
    (stage_dir / "gtk-4.0").mkdir(parents=True, exist_ok=True)

    (stage_dir / "cinnamon" / "cinnamon.css").write_text(_cinnamon_override_css(palette), encoding="utf-8")
    (stage_dir / "cinnamon" / "theme.json").write_text(
        '{\n  "cinnamon-theme": {\n    "name": "Pigmint",\n    "author": "Pigmint"\n  }\n}\n',
        encoding="utf-8",
    )
    (stage_dir / "gtk-3.0" / "gtk.css").write_text(_gtk3_override_css(palette), encoding="utf-8")
    (stage_dir / "gtk-4.0" / "gtk.css").write_text(_gtk4_override_css(palette), encoding="utf-8")
    if palette.mode == "light":
        (stage_dir / "gtk-3.0" / "gtk-dark.css").write_text('@import url("gtk.css");\n', encoding="utf-8")
        (stage_dir / "gtk-4.0" / "gtk-dark.css").write_text('@import url("gtk.css");\n', encoding="utf-8")
    else:
        (stage_dir / "gtk-3.0" / "gtk-dark.css").write_text(_gtk3_override_css(palette), encoding="utf-8")
        (stage_dir / "gtk-4.0" / "gtk-dark.css").write_text(_gtk4_override_css(palette), encoding="utf-8")


def _read_ini_setting_value(text: str, section: str, key: str) -> Optional[str]:
    in_section = False
    target_section = section.lower()
    target_key = key.lower()
    for line in text.splitlines():
        sec_match = _INI_SECTION_RE.match(line)
        if sec_match:
            in_section = sec_match.group(1).strip().lower() == target_section
            continue
        if not in_section:
            continue
        kv_match = _INI_KV_RE.match(line)
        if kv_match and kv_match.group(2).lower() == target_key:
            return kv_match.group(4).strip()
    return None


def _upsert_ini_setting(text: str, section: str, key: str, value: Optional[str]) -> str:
    """Update, insert, or delete a key inside [section] while preserving comments and formatting."""
    lines = text.splitlines(keepends=True)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"

    target_section = section.lower()
    target_key = key.lower()
    in_section = False
    section_found = False
    section_end = len(lines)
    key_index: Optional[int] = None

    for idx, line in enumerate(lines):
        sec_match = _INI_SECTION_RE.match(line)
        if sec_match:
            if in_section:
                section_end = idx
                in_section = False
            if sec_match.group(1).strip().lower() == target_section:
                in_section = True
                section_found = True
            continue
        if in_section:
            kv_match = _INI_KV_RE.match(line)
            if kv_match and kv_match.group(2).lower() == target_key:
                key_index = idx

    if value is None:
        if key_index is not None:
            del lines[key_index]
        return "".join(lines)

    if key_index is not None:
        kv_match = _INI_KV_RE.match(lines[key_index])
        assert kv_match is not None
        lines[key_index] = f"{kv_match.group(1)}{kv_match.group(2)}{kv_match.group(3)}{value}\n"
        return "".join(lines)

    new_line = f"{key}={value}\n"
    if section_found:
        insert_at = section_end
        while insert_at > 0 and lines[insert_at - 1].strip() == "":
            insert_at -= 1
        lines.insert(insert_at, new_line)
        return "".join(lines)

    if lines and lines[-1].strip() != "":
        lines.append("\n")
    lines.append(f"[{section}]\n")
    lines.append(new_line)
    return "".join(lines)


def snapshot_gtk_settings(paths: PigmintPaths) -> Dict[str, Dict[str, Optional[str]]]:
    """Snapshot gtk-application-prefer-dark-theme from GTK3/GTK4 settings.ini files."""
    xdg_config = paths.config_dir.parent
    snapshot: Dict[str, Dict[str, Optional[str]]] = {}
    for rel in _GTK_SETTINGS_SUBPATHS:
        ini_path = xdg_config / rel
        if ini_path.is_file():
            try:
                raw = ini_path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                raw = ""
            snapshot[rel] = {
                "existed": "true",
                "value": _read_ini_setting_value(raw, "Settings", _PREFER_DARK_KEY),
            }
        else:
            snapshot[rel] = {"existed": "false", "value": None}
    return snapshot


def _write_gtk_prefer_dark(xdg_config: Path, prefer_dark: bool) -> List[str]:
    val = "1" if prefer_dark else "0"
    written: List[str] = []
    for rel in _GTK_SETTINGS_SUBPATHS:
        ini_path = xdg_config / rel
        raw = ""
        if ini_path.is_file():
            try:
                raw = ini_path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
        updated = _upsert_ini_setting(raw, "Settings", _PREFER_DARK_KEY, val)
        if updated != raw or not ini_path.is_file():
            atomic_write_text(ini_path, updated)
        written.append(str(ini_path))
    return written


def cleanup_gtk_settings(
    paths: PigmintPaths,
    gtk_backup: Optional[Dict[str, object]] = None,
) -> List[str]:
    """Restore original gtk-application-prefer-dark-theme in GTK3/GTK4 settings.ini files."""
    xdg_config = paths.config_dir.parent
    cleaned: List[str] = []
    for rel in _GTK_SETTINGS_SUBPATHS:
        ini_path = xdg_config / rel
        if not ini_path.is_file():
            continue
        try:
            raw = ini_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        orig_val: Optional[str] = None
        existed_before = True
        if isinstance(gtk_backup, dict):
            entry = gtk_backup.get(rel)
            if isinstance(entry, dict):
                raw_val = entry.get("value")
                orig_val = str(raw_val) if isinstance(raw_val, str) else None
                if str(entry.get("existed", "true")).lower() == "false":
                    existed_before = False
        updated = _upsert_ini_setting(raw, "Settings", _PREFER_DARK_KEY, orig_val)
        if not existed_before and orig_val is None and updated.strip() in ("", "[Settings]"):
            if not ini_path.is_symlink():
                try:
                    ini_path.unlink()
                    cleaned.append(str(ini_path))
                except OSError:
                    pass
        elif updated != raw:
            atomic_write_text(ini_path, updated)
            cleaned.append(str(ini_path))
    return cleaned


def _write_index_theme(
    stage_dir: Path,
    theme_name: str,
    icon_theme_name: str,
    palette: Palette,
    cursor_theme: str = "Bibata-Modern-Classic",
    has_metacity: bool = True,
) -> None:
    lines = [
        "[Desktop Entry]",
        "Type=X-GNOME-Metatheme",
        f"Name={theme_name}",
        f"Comment=Dynamic wallpaper-derived Linux Mint theme ({palette.mode})",
        "Encoding=UTF-8",
        "",
        "[X-GNOME-Metatheme]",
        f"GtkTheme={theme_name}",
        f"IconTheme={icon_theme_name}",
        f"CursorTheme={cursor_theme}",
    ]
    if has_metacity:
        lines.append(f"MetacityTheme={theme_name}")
    (stage_dir / "index.theme").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _build_remapped_theme(ctx: TargetContext) -> Tuple[Path, List[str]]:
    """Build `~/.themes/<Pigmint-Slot>` from Mint-Y[-Dark] using OKLab color remapping."""
    palette = ctx.palette
    themes_dir = ctx.paths.themes_dir
    themes_dir.mkdir(parents=True, exist_ok=True)

    base_name = "Mint-Y-Dark" if palette.mode == "dark" else "Mint-Y"
    base_dir = ctx.system_themes_dir / base_name
    if not base_dir.is_dir():
        alt_dir = ctx.system_themes_dir / "Mint-Y"
        base_dir = alt_dir if alt_dir.is_dir() else base_dir

    target_dir = themes_dir / ctx.theme_name
    stage_dir = themes_dir / f".{ctx.theme_name}.staging"
    if stage_dir.exists():
        shutil.rmtree(stage_dir)

    written: List[str] = []
    css_cache: Dict[str, RGB] = {}
    png_cache: Dict[RGB, RGB] = {}

    try:
        if base_dir.is_dir():
            base_mtime_ns = base_dir.stat().st_mtime_ns
            themes_cache_dir = _cache_root(ctx) / "themes"
            cache_key = _theme_cache_key(base_dir, base_mtime_ns, palette)
            cache_entry = themes_cache_dir / cache_key

            cache_hit = False
            if cache_entry.is_dir():
                try:
                    _materialize_tree(
                        cache_entry,
                        stage_dir,
                        exclude_names=_EXCLUDED_CACHE_FILES,
                        hardlink=True,
                    )
                    cache_hit = True
                    try:
                        os.utime(cache_entry, None)
                        _evict_lru_cache(themes_cache_dir, _MAX_CACHED_THEMES, keep_name=cache_key)
                    except OSError:
                        pass
                except OSError:
                    if stage_dir.exists():
                        shutil.rmtree(stage_dir, ignore_errors=True)
                    cache_hit = False

            if not cache_hit:
                stage_dir.mkdir(parents=True, exist_ok=True)
                acc_lch = rgb_to_oklch(hex_to_rgb(palette.accent))
                bg_lch = rgb_to_oklch(hex_to_rgb(palette.background))

                # Single-pass walk directly from base_dir -> stage_dir (no copytree double-I/O)
                text_exts = {".css", ".xml", ".svg", ".rc"}
                override_css: Dict[str, str] = {
                    "cinnamon/cinnamon.css": _cinnamon_override_css(palette),
                    "gtk-3.0/gtk.css": _gtk3_override_css(palette),
                    "gtk-4.0/gtk.css": _gtk4_override_css(palette),
                }
                if palette.mode == "dark":
                    override_css["gtk-3.0/gtk-dark.css"] = _gtk3_override_css(palette)
                    override_css["gtk-4.0/gtk-dark.css"] = _gtk4_override_css(palette)

                png_tasks: List[Tuple[Path, Path]] = []
                for root, dirnames, filenames in os.walk(base_dir, followlinks=False):
                    root_path = Path(root)
                    rel_root = root_path.relative_to(base_dir)
                    out_dir = stage_dir if rel_root == Path(".") else stage_dir / rel_root
                    out_dir.mkdir(parents=True, exist_ok=True)

                    for dname in dirnames:
                        src_d = root_path / dname
                        dst_d = out_dir / dname
                        if src_d.is_symlink():
                            os.symlink(os.readlink(src_d), dst_d)
                        else:
                            dst_d.mkdir(parents=True, exist_ok=True)

                    for fname in filenames:
                        if rel_root == Path(".") and fname == "index.theme":
                            continue
                        src_path = root_path / fname
                        dst_path = out_dir / fname
                        rel_path = src_path.relative_to(base_dir)
                        rel_parts = rel_path.parts
                        rel_posix = rel_path.as_posix()
                        if palette.mode == "light" and rel_posix in _GTK_DARK_REL_PATHS:
                            dst_path.write_text('@import url("gtk.css");\n', encoding="utf-8")
                            continue
                        if src_path.is_symlink():
                            os.symlink(os.readlink(src_path), dst_path)
                            continue
                        if src_path.suffix.lower() in text_exts or fname in ("gtkrc", "themerc"):
                            try:
                                raw = src_path.read_text(encoding="utf-8")
                            except UnicodeDecodeError:
                                shutil.copy2(src_path, dst_path)
                                continue
                            if "#" in raw or "rgb" in raw:
                                remapped = remap_css_colors(
                                    raw, palette, css_cache, acc_lch=acc_lch, bg_lch=bg_lch
                                )
                            else:
                                remapped = raw
                            override = override_css.get(rel_posix)
                            if override is not None:
                                remapped = remapped + "\n" + override
                            if remapped != raw:
                                dst_path.write_text(remapped, encoding="utf-8")
                            else:
                                shutil.copy2(src_path, dst_path)
                        elif src_path.suffix.lower() == ".png" and "assets" in rel_parts:
                            png_tasks.append((src_path, dst_path))
                        else:
                            shutil.copy2(src_path, dst_path)

                if png_tasks:
                    png_lock = threading.Lock()
                    max_workers = min(8, max(2, os.cpu_count() or 4))

                    def _process_png(task: Tuple[Path, Path]) -> None:
                        src_p, dst_p = task
                        try:
                            remap_png_accent(
                                src_p,
                                dst_p,
                                palette,
                                png_cache,
                                acc_lch=acc_lch,
                                bg_lch=bg_lch,
                                lock=png_lock,
                            )
                        except OSError:
                            pass

                    with ThreadPoolExecutor(max_workers=max_workers) as pool:
                        list(pool.map(_process_png, png_tasks))

                _save_tree_to_cache(
                    stage_dir,
                    themes_cache_dir,
                    cache_key,
                    exclude_names=_EXCLUDED_CACHE_FILES,
                    max_entries=_MAX_CACHED_THEMES,
                )
        else:
            _create_fallback_theme(stage_dir, palette)

        cursor_theme = ctx.gsettings.get("org.cinnamon.desktop.interface", "cursor-theme") or "DMZ-White"
        has_metacity = (stage_dir / "metacity-1").is_dir()
        _write_index_theme(
            stage_dir,
            ctx.theme_name,
            ctx.icon_theme_name,
            palette,
            cursor_theme=cursor_theme,
            has_metacity=has_metacity,
        )

        if target_dir.exists() or target_dir.is_symlink():
            if target_dir.is_symlink():
                target_dir.unlink()
            else:
                shutil.rmtree(target_dir)
        stage_dir.replace(target_dir)
        written.append(str(target_dir))
    except Exception:
        if stage_dir.exists():
            shutil.rmtree(stage_dir, ignore_errors=True)
        raise

    # Maintain convenient symlink ~/.themes/Pigmint -> active generation (never overwrite a user's real dir)
    symlink_path = themes_dir / "Pigmint"
    if symlink_path.is_symlink():
        symlink_path.unlink()
    if not symlink_path.exists():
        symlink_path.symlink_to(ctx.theme_name)

    # Update user ~/.config/gtk-3.0/gtk.css and gtk-4.0/gtk.css cleanly with marker blocks
    xdg_config = ctx.paths.config_dir.parent
    gtk3_user = xdg_config / "gtk-3.0" / "gtk.css"
    gtk4_user = xdg_config / "gtk-4.0" / "gtk.css"
    upsert_marked_block(gtk3_user, _gtk3_override_css(palette).strip())
    upsert_marked_block(gtk4_user, _gtk4_override_css(palette).strip())
    written.extend([str(gtk3_user), str(gtk4_user)])

    return target_dir, written


def apply_cinnamon_gtk(ctx: TargetContext) -> TargetResult:
    """Build and activate the monotonic-generation Cinnamon + GTK2/3/4 + Libadwaita + Metacity theme."""
    if ctx.dry_run:
        return TargetResult(
            name="cinnamon_gtk",
            status="applied",
            message=f"Would build {ctx.theme_name} ({ctx.palette.mode}) and update Cinnamon/GTK gsettings",
        )

    try:
        target_dir, files = _build_remapped_theme(ctx)
    except Exception as exc:
        return TargetResult(name="cinnamon_gtk", status="failed", message=str(exc))

    xdg_config = ctx.paths.config_dir.parent
    files.extend(_write_gtk_prefer_dark(xdg_config, prefer_dark=(ctx.palette.mode == "dark")))

    color_scheme = "prefer-dark" if ctx.palette.mode == "dark" else "prefer-light"
    g = ctx.gsettings
    ok_cinn = g.set("org.cinnamon.theme", "name", ctx.theme_name)
    ok_gtk = g.set("org.cinnamon.desktop.interface", "gtk-theme", ctx.theme_name)
    g.set("org.gnome.desktop.interface", "gtk-theme", ctx.theme_name)
    if (target_dir / "metacity-1").is_dir():
        g.set("org.cinnamon.desktop.wm.preferences", "theme", ctx.theme_name)
    g.set("org.x.apps.portal", "color-scheme", color_scheme)
    g.set("org.gnome.desktop.interface", "color-scheme", color_scheme)

    activation_failed = (
        (g.has_schema("org.cinnamon.theme") or g.has_schema("org.cinnamon.desktop.interface"))
        and not (ok_cinn or ok_gtk)
    )

    # Prune strictly Pigmint-<digits> older directories only when activation succeeded
    if ok_cinn or ok_gtk:
        for entry in ctx.paths.themes_dir.iterdir():
            if (
                entry.is_dir()
                and not entry.is_symlink()
                and _GENERATED_THEME_RE.match(entry.name)
                and entry.name != ctx.theme_name
            ):
                shutil.rmtree(entry, ignore_errors=True)

    if activation_failed:
        return TargetResult(
            name="cinnamon_gtk",
            status="failed",
            message=f"Built {ctx.theme_name} but could not activate Cinnamon/GTK theme",
            files_written=files,
        )

    return TargetResult(
        name="cinnamon_gtk",
        status="applied",
        message=f"Activated {ctx.theme_name} ({ctx.palette.mode}, accent {ctx.palette.accent})",
        files_written=files,
    )
