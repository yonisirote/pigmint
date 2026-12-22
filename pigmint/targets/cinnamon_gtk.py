"""Cinnamon shell, GTK3, GTK4, libadwaita/libadapta, GTK2, and Metacity theme generator."""

from __future__ import annotations

import os
import re
import shutil
from pathlib import Path
from typing import Dict, List, Tuple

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
from pigmint.targets.base import TargetContext, TargetResult, upsert_marked_block

_CSS_COLOR_RE = re.compile(
    r"((?<!url\()(?<!id=\")(?<!href=\")#[0-9a-fA-F]{6}\b|(?<!url\()(?<!id=\")(?<!href=\")#[0-9a-fA-F]{3}\b"
    r"|rgba?\(\s*\d+\s*,\s*\d+\s*,\s*\d+(?:\s*,\s*[0-9.]+)?\s*\))"
)
_GENERATED_THEME_RE = re.compile(r"^Pigmint-\d+$")

_MINT_GREEN_BASE_L = 0.655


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
    _, _, H_bg = bg_lch

    # 1. Mint-Y green accent band (OKLCH hue ~115..170 deg with noticeable chroma)
    if 112.0 <= H <= 172.0 and C >= 0.04:
        delta_L = L - _MINT_GREEN_BASE_L
        new_L = max(0.18, min(0.92, L_acc + delta_L * 0.75))
        new_C = max(0.03, min(0.28, C_acc * (0.7 + 0.35 * min(1.3, C / 0.16))))
        return oklch_to_rgb((new_L, new_C, H_acc))

    # 2. Neutral grays (surfaces, panels, borders, text): softly tint toward wallpaper surface hue
    if C <= 0.028 and palette.surface_tint > 0.01:
        tint_chroma = min(0.032, palette.surface_tint * 0.032)
        if L > 0.94 or L < 0.07:
            tint_chroma *= 0.45
        # Preserve text readability & surface hierarchy
        return oklch_to_rgb((L, max(C, tint_chroma), H_bg))

    return rgb


def remap_css_colors(text: str, palette: Palette, cache: Dict[str, RGB]) -> str:
    """Remap hex and rgb()/rgba() tokens in CSS/XML/GTKRC text perceptually."""
    acc_lch = rgb_to_oklch(hex_to_rgb(palette.accent))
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


def remap_png_accent(src_path: Path, dst_path: Path, palette: Palette, cache: Dict[RGB, RGB]) -> None:
    """Recolor green Mint-Y accent pixels in small GTK/widget PNG assets."""
    acc_lch = rgb_to_oklch(hex_to_rgb(palette.accent))
    bg_lch = rgb_to_oklch(hex_to_rgb(palette.background))

    with Image.open(src_path) as im:
        rgba = im.convert("RGBA")
        colors = rgba.getcolors(maxcolors=1024)
        if colors is not None:
            needs_remap = False
            for _count, (r, g, b, a) in colors:
                if a == 0:
                    continue
                _L, C, H = rgb_to_oklch((r, g, b))
                if (112.0 <= H <= 172.0 and C >= 0.04) or (
                    palette.surface_tint > 0.01 and C <= 0.028
                ):
                    needs_remap = True
                    break
            if not needs_remap:
                if src_path != dst_path:
                    shutil.copy2(src_path, dst_path)
                return
        pixels = list(rgba.get_flattened_data() if hasattr(rgba, "get_flattened_data") else rgba.getdata())
        new_pixels = []
        changed = False
        for r, g, b, a in pixels:
            if a == 0:
                new_pixels.append((r, g, b, 0))
                continue
            key = (r, g, b)
            mapped = cache.get(key)
            if mapped is None:
                mapped = _remap_rgb_token(key, 1.0, palette, acc_lch, bg_lch)
                cache[key] = mapped
            if mapped != key:
                changed = True
            new_pixels.append((mapped[0], mapped[1], mapped[2], a))
        if changed:
            out = Image.new("RGBA", rgba.size)
            out.putdata(new_pixels)
            out.save(dst_path, format="PNG")
        elif src_path != dst_path:
            shutil.copy2(src_path, dst_path)


def _cinnamon_override_css(palette: Palette) -> str:
    panel_alpha = "0.94" if palette.mode == "dark" else "0.96"
    r, g, b = hex_to_rgb(palette.panel_bg)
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
.notification, .osd-window, .modal-dialog {{
    background-color: {palette.dialog_bg};
    color: {palette.foreground};
    border-color: {palette.border};
}}
.toggle-switch-us:checked, .toggle-switch-intl:checked {{
    background-color: {palette.accent};
}}
"""


def _gtk3_override_css(palette: Palette) -> str:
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
@define-color wm_border {palette.border};
@define-color wm_border_unfocused {palette.border};
@define-color wm_highlight {palette.lighter_background};
@define-color wm_icon_close_bg {palette.on_accent};

window, .background {{
    background-color: {palette.window_bg};
    color: {palette.foreground};
}}
headerbar, .titlebar {{
    background-color: {palette.header_bg};
    color: {palette.foreground};
    border-color: {palette.border};
}}
.nemo-window .sidebar,
placessidebar,
.sidebar {{
    background-color: {palette.sidebar_bg};
    color: {palette.foreground};
}}
.nemo-window .view,
.nemo-window iconview,
treeview.view {{
    background-color: {palette.view_bg};
    color: {palette.foreground};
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
            shutil.copytree(base_dir, stage_dir, symlinks=True)

            # Remap text/CSS/XML/SVG/gtkrc files and append semantic overrides in the same pass
            text_exts = {".css", ".xml", ".svg", ".rc"}
            override_css: Dict[str, str] = {
                "cinnamon/cinnamon.css": _cinnamon_override_css(palette),
                "gtk-3.0/gtk.css": _gtk3_override_css(palette),
                "gtk-4.0/gtk.css": _gtk4_override_css(palette),
            }
            if palette.mode == "dark":
                override_css["gtk-3.0/gtk-dark.css"] = _gtk3_override_css(palette)
                override_css["gtk-4.0/gtk-dark.css"] = _gtk4_override_css(palette)
            for root, _, files in os.walk(stage_dir):
                root_path = Path(root)
                for fname in files:
                    fpath = root_path / fname
                    if fpath.is_symlink():
                        continue
                    rel_parts = fpath.relative_to(stage_dir).parts
                    rel_posix = "/".join(rel_parts)
                    if fpath.suffix.lower() in text_exts or fname in ("gtkrc", "themerc"):
                        try:
                            raw = fpath.read_text(encoding="utf-8")
                        except UnicodeDecodeError:
                            continue
                        remapped = remap_css_colors(raw, palette, css_cache)
                        override = override_css.get(rel_posix)
                        if override is not None:
                            remapped = remapped + "\n" + override
                        if remapped != raw:
                            fpath.write_text(remapped, encoding="utf-8")
                    elif fpath.suffix.lower() == ".png" and "assets" in rel_parts:
                        try:
                            remap_png_accent(fpath, fpath, palette, png_cache)
                        except OSError:
                            pass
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
