"""Dual-slot Mint-Y folder icon theme generator with PNG perceptual recoloring and SVG fallback."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Dict, List, Tuple

from PIL import Image

from pigmint.oklab import RGB, hex_to_rgb, oklch_to_rgb, rgb_to_oklch
from pigmint.palette import Palette
from pigmint.targets.base import TargetContext, TargetResult

_GENERATED_ICON_RE = re.compile(r"^Pigmint-Icons-\d+$")

_FALLBACK_ICON_NAMES = (
    "folder",
    "folder-home",
    "folder-documents",
    "folder-downloads",
    "folder-download",
    "folder-music",
    "folder-pictures",
    "folder-videos",
    "folder-templates",
    "folder-publicshare",
    "user-desktop",
    "user-home",
    "inode-directory",
)


def _recolor_folder_png(src_path: Path, dst_path: Path, palette: Palette, cache: Dict[RGB, RGB]) -> None:
    """Recolor green Mint-Y folder hues in a PNG icon while preserving shadows and glyphs."""
    body_lch = rgb_to_oklch(hex_to_rgb(palette.folder_body))
    L_body, C_body, H_body = body_lch
    mint_folder_ref_L = 0.68

    with Image.open(src_path) as im:
        rgba = im.convert("RGBA")
        colors = rgba.getcolors(maxcolors=1024)
        if colors is not None:
            has_recolorable = False
            for _count, (r, g, b, a) in colors:
                if a == 0:
                    continue
                _L, C, H = rgb_to_oklch((r, g, b))
                if 98.0 <= H <= 185.0 and C >= 0.025:
                    has_recolorable = True
                    break
            if not has_recolorable:
                dst_path.parent.mkdir(parents=True, exist_ok=True)
                if src_path != dst_path:
                    shutil.copy2(src_path, dst_path)
                return
        pixels = list(rgba.get_flattened_data() if hasattr(rgba, "get_flattened_data") else rgba.getdata())
        out_pixels: List[Tuple[int, int, int, int]] = []
        changed = False
        for r, g, b, a in pixels:
            if a == 0:
                out_pixels.append((r, g, b, 0))
                continue
            key = (r, g, b)
            mapped = cache.get(key)
            if mapped is None:
                L, C, H = rgb_to_oklch(key)
                # Mint-Y default green/olive folder band
                if 98.0 <= H <= 185.0 and C >= 0.025:
                    new_L = max(0.14, min(0.92, L_body + (L - mint_folder_ref_L) * 0.85))
                    new_C = max(0.02, min(0.24, C_body * (0.55 + 0.45 * min(1.3, C / 0.14))))
                    mapped = oklch_to_rgb((new_L, new_C, H_body))
                else:
                    mapped = key
                cache[key] = mapped
            if mapped != key:
                changed = True
            out_pixels.append((mapped[0], mapped[1], mapped[2], a))

        dst_path.parent.mkdir(parents=True, exist_ok=True)
        if changed:
            out = Image.new("RGBA", rgba.size)
            out.putdata(out_pixels)
            out.save(dst_path, format="PNG")
        else:
            shutil.copy2(src_path, dst_path)


def _folder_svg(palette: Palette, symbol: str = "") -> str:
    glyph = ""
    if symbol == "home":
        glyph = f'<path d="M24 38v-7h4v7h5v-9h3L32 22l-8 7h3v9z" fill="{palette.folder_symbol}" opacity="0.88"/>'
    elif symbol == "music":
        glyph = f'<circle cx="29" cy="39" r="3" fill="{palette.folder_symbol}" opacity="0.88"/><path d="M31 28v11h2V31l6-1v7h2V26z" fill="{palette.folder_symbol}" opacity="0.88"/>'
    elif symbol == "docs":
        glyph = f'<rect x="25" y="27" width="14" height="16" rx="2" fill="none" stroke="{palette.folder_symbol}" stroke-width="2" opacity="0.85"/>'
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" width="64" height="64">\n'
        f'  <path d="M6 16a4 4 0 0 1 4-4h14l5 5h25a4 4 0 0 1 4 4v5H6z" fill="{palette.folder_tab}"/>\n'
        f'  <rect x="6" y="20" width="52" height="32" rx="4" fill="{palette.folder_body}"/>\n'
        f'  <rect x="6" y="20" width="52" height="3" fill="{palette.accent_hover}" opacity="0.45"/>\n'
        f"  {glyph}\n"
        "</svg>\n"
    )


def _write_mint_index(stage_dir: Path, theme_name: str, subdirs: List[str], scalable: bool = False) -> None:
    lines = [
        "[Icon Theme]",
        f"Name={theme_name}",
        "Comment=Pigmint dynamic folder icons inheriting Mint-Y",
        "Inherits=Mint-Y,Adwaita,gnome,hicolor",
        f"Directories={','.join(subdirs)}",
        "",
    ]
    if scalable:
        for d in subdirs:
            lines.extend(
                [
                    f"[{d}]",
                    "Size=64",
                    "MinSize=16",
                    "MaxSize=512",
                    "Context=Places",
                    "Type=Scalable",
                    "",
                ]
            )
    else:
        for d in subdirs:
            size_token = d.split("/", 1)[1]
            if size_token in ("symbolic", "scalable"):
                size_val = 16 if size_token == "symbolic" else 64
                lines.extend([f"[{d}]", f"Size={size_val}", "MinSize=16", "MaxSize=512", "Context=Places", "Type=Scalable", ""])
                continue
            scale = 2 if size_token.endswith("@2x") else 1
            num_part = size_token.replace("@2x", "")
            if not num_part.isdigit():
                lines.extend([f"[{d}]", "Size=48", "MinSize=16", "MaxSize=512", "Context=Places", "Type=Scalable", ""])
                continue
            base_size = int(num_part)
            lines.extend([f"[{d}]", f"Size={base_size}", f"Scale={scale}", "Context=Places", "Type=Fixed", ""])

    (stage_dir / "index.theme").write_text("\n".join(lines), encoding="utf-8")


def apply_icons(ctx: TargetContext) -> TargetResult:
    """Build dual-slot Pigmint icon theme and set icon-theme gsettings."""
    if ctx.dry_run:
        return TargetResult(
            name="icons",
            status="applied",
            message=f"Would generate {ctx.icon_theme_name} (folder {ctx.palette.folder_body})",
        )

    icons_dir = ctx.paths.icons_dir
    icons_dir.mkdir(parents=True, exist_ok=True)
    target_dir = icons_dir / ctx.icon_theme_name
    stage_dir = icons_dir / f".{ctx.icon_theme_name}.staging"
    if stage_dir.exists():
        shutil.rmtree(stage_dir)
    stage_dir.mkdir(parents=True, exist_ok=True)

    mint_places = ctx.system_icons_dir / "Mint-Y" / "places"
    cache: Dict[RGB, RGB] = {}
    subdirs: List[str] = []

    try:
        if mint_places.is_dir():
            for size_dir in sorted(mint_places.iterdir()):
                if not size_dir.is_dir():
                    continue
                rel_sub = f"places/{size_dir.name}"
                out_sub = stage_dir / rel_sub
                out_sub.mkdir(parents=True, exist_ok=True)
                subdirs.append(rel_sub)

                # First pass: regular files; second pass: symlinks
                symlinks: List[Tuple[Path, str]] = []
                for entry in sorted(size_dir.iterdir()):
                    dst = out_sub / entry.name
                    if entry.is_symlink():
                        symlinks.append((dst, os.readlink(entry)))
                    elif entry.is_file() and entry.suffix.lower() == ".png" and size_dir.name != "symbolic":
                        _recolor_folder_png(entry, dst, ctx.palette, cache)
                    elif entry.is_file():
                        shutil.copy2(entry, dst)
                for dst, link_target in symlinks:
                    if not dst.exists() and not dst.is_symlink():
                        os.symlink(link_target, dst)

            _write_mint_index(stage_dir, ctx.icon_theme_name, subdirs, scalable=False)
        else:
            out_sub = stage_dir / "scalable" / "places"
            out_sub.mkdir(parents=True, exist_ok=True)
            for name in _FALLBACK_ICON_NAMES:
                sym = "home" if "home" in name else "music" if "music" in name else "docs" if "doc" in name else ""
                (out_sub / f"{name}.svg").write_text(_folder_svg(ctx.palette, sym), encoding="utf-8")
            subdirs = ["scalable/places"]
            _write_mint_index(stage_dir, ctx.icon_theme_name, subdirs, scalable=True)

        if target_dir.exists() or target_dir.is_symlink():
            if target_dir.is_symlink():
                target_dir.unlink()
            else:
                shutil.rmtree(target_dir)
        stage_dir.replace(target_dir)

        symlink_path = icons_dir / "Pigmint-Icons"
        if symlink_path.is_symlink():
            symlink_path.unlink()
        if not symlink_path.exists():
            symlink_path.symlink_to(ctx.icon_theme_name)

        cache_bin = shutil.which("gtk-update-icon-cache")
        if cache_bin:
            subprocess.run([cache_bin, "-f", "-q", "-t", str(target_dir)], capture_output=True, timeout=10, check=False)

    except Exception as exc:
        if stage_dir.exists():
            shutil.rmtree(stage_dir, ignore_errors=True)
        return TargetResult(name="icons", status="failed", message=str(exc))

    ok_icon = ctx.gsettings.set("org.cinnamon.desktop.interface", "icon-theme", ctx.icon_theme_name)
    ok_gnome = ctx.gsettings.set("org.gnome.desktop.interface", "icon-theme", ctx.icon_theme_name)
    activation_failed = (
        (
            ctx.gsettings.has_schema("org.cinnamon.desktop.interface")
            or ctx.gsettings.has_schema("org.gnome.desktop.interface")
        )
        and not (ok_icon or ok_gnome)
    )

    # Prune strictly Pigmint-Icons-<digits> older directories only when activation succeeded
    if ok_icon or ok_gnome:
        for entry in ctx.paths.icons_dir.iterdir():
            if (
                entry.is_dir()
                and not entry.is_symlink()
                and _GENERATED_ICON_RE.match(entry.name)
                and entry.name != ctx.icon_theme_name
            ):
                shutil.rmtree(entry, ignore_errors=True)

    if activation_failed:
        return TargetResult(
            name="icons",
            status="failed",
            message=f"Built {ctx.icon_theme_name} but could not activate icon theme",
            files_written=[str(target_dir)],
        )

    return TargetResult(
        name="icons",
        status="applied",
        message=f"Activated {ctx.icon_theme_name} (folder {ctx.palette.folder_body})",
        files_written=[str(target_dir)],
    )
