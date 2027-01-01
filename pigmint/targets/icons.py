"""Dual-slot folder icon theme generator supporting Mint-Y, Mint-L, Mint-X, and installed icon themes."""

from __future__ import annotations

import hashlib
import math
import os
import re
import shutil
import subprocess
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Set, Tuple

from PIL import Image

from pigmint.oklab import RGB, hex_to_rgb, oklch_to_rgb, parse_color, rgb_to_hex, rgb_to_oklch
from pigmint.palette import Palette
from pigmint.state import load_backup
from pigmint.targets.base import TargetContext, TargetResult

_GENERATED_ICON_RE = re.compile(r"^Pigmint-Icons-\d+$")
_MINT_FAMILIES: Tuple[str, ...] = ("Mint-Y", "Mint-L", "Mint-X")
_MINT_VARIANT_RE = re.compile(r"^(Mint-[YLX])-.+$")
_IGNORED_ICON_THEMES = frozenset({"default", "hicolor", "LoginIcons"})

_MINT_HUE_BAND: Tuple[float, float] = (98.0, 185.0)
_MINT_REF_L = 0.68
_NON_MINT_HUE_HALF_WIDTH = 55.0
_GENERIC_INHERIT_FALLBACKS = frozenset({"Adwaita", "gnome", "hicolor", "Mint-Y"})

_ICON_CACHE_VERSION = "v4"
_MAX_CACHED_ICONS = 8
_EXCLUDED_ICON_CACHE_FILES = frozenset({"index.theme", "icon-theme.cache"})

_SVG_COLOR_RE = re.compile(
    r"((?<!url\()(?<!id=\")(?<!href=\")#[0-9a-fA-F]{6}\b"
    r"|(?<!url\()(?<!id=\")(?<!href=\")#[0-9a-fA-F]{3}\b"
    r"|rgba?\(\s*[0-9]+(?:\.[0-9]+)?%?\s*,\s*[0-9]+(?:\.[0-9]+)?%?\s*,\s*[0-9]+(?:\.[0-9]+)?%?(?:\s*,\s*[0-9.]+)?\s*\))",
    re.IGNORECASE,
)
_RGBA_ALPHA_RE = re.compile(
    r"^rgba\(\s*[0-9]+(?:\.[0-9]+)?%?\s*,\s*[0-9]+(?:\.[0-9]+)?%?\s*,\s*[0-9]+(?:\.[0-9]+)?%?\s*,\s*([0-9.]+)\s*\)$",
    re.IGNORECASE,
)
_RGB_PCT_RE = re.compile(
    r"^rgba?\(\s*([0-9]+(?:\.[0-9]+)?)%\s*,\s*([0-9]+(?:\.[0-9]+)?)%\s*,\s*([0-9]+(?:\.[0-9]+)?)%"
    r"(?:\s*,\s*([0-9]+(?:\.[0-9]+)?))?\s*\)$",
    re.IGNORECASE,
)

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


def _is_ignored_theme(name: str) -> bool:
    return (
        not name
        or name.startswith(".")
        or name.startswith("Pigmint-Icons")
        or name.startswith("ubuntu-mono-")
        or name in _IGNORED_ICON_THEMES
    )


def _is_mint_theme(name: str) -> bool:
    return name in _MINT_FAMILIES or name.startswith("Mint-")


def _hue_in_band(hue: float, hue_band: Tuple[float, float]) -> bool:
    """Return True if hue (degrees) lies inside hue_band, handling 0/360 wraparound."""
    h = hue % 360.0
    low = hue_band[0] % 360.0
    high = hue_band[1] % 360.0
    if low <= high:
        return low <= h <= high
    return h >= low or h <= high


def _search_roots(system_icons_dir: Path, home: Optional[Path] = None, icons_dir: Optional[Path] = None) -> List[Path]:
    candidates: List[Path] = [system_icons_dir]
    if icons_dir is not None:
        candidates.append(icons_dir)
    if home is not None:
        if icons_dir is None:
            candidates.append(home / ".icons")
        candidates.append(home / ".local" / "share" / "icons")
    roots: List[Path] = []
    seen: Set[Path] = set()
    for path in candidates:
        try:
            resolved = path.resolve()
        except OSError:
            resolved = path
        if resolved not in seen:
            seen.add(resolved)
            roots.append(path)
    return roots


def _find_places_dir(name: str, roots: List[Path]) -> Optional[Path]:
    for root in roots:
        places = root / name / "places"
        if places.is_dir():
            return places
    return None


def _find_theme_dir(name: str, roots: List[Path]) -> Optional[Path]:
    for root in roots:
        candidate = root / name
        if (candidate / "places").is_dir():
            return candidate
    for root in roots:
        candidate = root / name
        if (candidate / "index.theme").is_file():
            return candidate
    return None


def _read_theme_inherits(theme_dir: Path) -> List[str]:
    """Parse Inherits= entries from the [Icon Theme] section of index.theme."""
    index_path = theme_dir / "index.theme"
    if not index_path.is_file():
        return []
    try:
        text = index_path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return []
    in_header = False
    inherits: List[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            in_header = line == "[Icon Theme]"
            continue
        if in_header and "=" in line:
            key, val = line.split("=", 1)
            if key.strip() == "Inherits":
                for item in val.split(","):
                    cleaned = item.strip()
                    if cleaned and cleaned not in inherits:
                        inherits.append(cleaned)
                break
    return inherits


def _collect_inherited_places_dirs(base_name: str, roots: List[Path]) -> List[Path]:
    """Collect ordered places/ directories (parent -> child) for base_name.

    Stops before generic fallback themes (Adwaita, gnome, hicolor, Mint-Y)
    unless base_name itself is one of those themes.
    """
    ordered: List[Path] = []
    visited: Set[str] = set()
    seen_paths: Set[Path] = set()

    def _visit(name: str, *, is_root: bool) -> None:
        if not name or name in visited or name.startswith("Pigmint-Icons"):
            return
        if not is_root and name in _GENERIC_INHERIT_FALLBACKS:
            return
        visited.add(name)
        theme_dir = _find_theme_dir(name, roots)
        if theme_dir is None:
            return
        for parent in _read_theme_inherits(theme_dir):
            _visit(parent, is_root=False)
        places_dir = theme_dir / "places"
        if places_dir.is_dir():
            try:
                resolved = places_dir.resolve()
            except OSError:
                resolved = places_dir
            if resolved not in seen_paths:
                seen_paths.add(resolved)
                ordered.append(places_dir)

    _visit(base_name, is_root=True)
    return ordered


def _parse_svg_color(token: str) -> Tuple[RGB, float]:
    """Parse hex, rgb()/rgba(), or percentage rgb(r%, g%, b%) SVG color token."""
    pct_match = _RGB_PCT_RE.match(token.strip())
    if pct_match:
        r = max(0, min(255, int(round(float(pct_match.group(1)) * 2.55))))
        g = max(0, min(255, int(round(float(pct_match.group(2)) * 2.55))))
        b = max(0, min(255, int(round(float(pct_match.group(3)) * 2.55))))
        alpha = 1.0 if pct_match.group(4) is None else max(0.0, min(1.0, float(pct_match.group(4))))
        return (r, g, b), alpha
    return parse_color(token)


def _normalize_mint_variant(name: str, roots: List[Path]) -> str:
    match = _MINT_VARIANT_RE.match(name)
    if match:
        family = match.group(1)
        if _find_places_dir(family, roots) is not None:
            return family
    return name


def discover_icon_bases(
    system_icons_dir: Path = Path("/usr/share/icons"),
    home: Optional[Path] = None,
) -> List[str]:
    """Discover installed icon themes containing a places/ directory.

    Collapses Mint-{Y,L,X}-<Color> sub-variants into their canonical base family
    when the base family exists, and orders Mint families first followed by all
    other themes alphabetically.
    """
    roots = _search_roots(system_icons_dir, home=home)
    raw_names: Set[str] = set()
    for root in roots:
        if not root.is_dir():
            continue
        try:
            entries = list(root.iterdir())
        except OSError:
            continue
        for entry in entries:
            if not entry.is_dir() or _is_ignored_theme(entry.name):
                continue
            if (entry / "places").is_dir():
                raw_names.add(entry.name)

    collapsed: Set[str] = set()
    for name in raw_names:
        match = _MINT_VARIANT_RE.match(name)
        if match and match.group(1) in raw_names:
            collapsed.add(match.group(1))
        else:
            collapsed.add(name)

    mint_ordered = [fam for fam in _MINT_FAMILIES if fam in collapsed]
    others = sorted((n for n in collapsed if n not in _MINT_FAMILIES), key=lambda s: (s.casefold(), s))
    return mint_ordered + others


def _resolve_icon_base(ctx: TargetContext) -> Tuple[Optional[str], Optional[Path]]:
    """Resolve the base icon theme name and its places/ directory for ctx."""
    roots = _search_roots(ctx.system_icons_dir, home=ctx.paths.home, icons_dir=ctx.paths.icons_dir)

    configured = (getattr(ctx.config, "icon_base", "auto") or "auto").strip()
    requested: Optional[str] = None
    if configured and configured.lower() != "auto":
        requested = configured
    else:
        backup = load_backup(ctx.paths)
        if isinstance(backup, dict) and isinstance(backup.get("gsettings"), dict):
            raw_backup = backup["gsettings"].get("org.cinnamon.desktop.interface::icon-theme")
            if raw_backup is not None:
                cleaned = str(raw_backup).strip().strip("'\"")
                if cleaned and not cleaned.startswith("Pigmint-Icons"):
                    requested = cleaned
        if not requested:
            live = ctx.gsettings.get("org.cinnamon.desktop.interface", "icon-theme")
            if live is not None:
                cleaned = str(live).strip().strip("'\"")
                if cleaned and not cleaned.startswith("Pigmint-Icons"):
                    requested = cleaned

    if requested and not requested.startswith("Pigmint-Icons"):
        normalized = _normalize_mint_variant(requested, roots)
        places = _find_places_dir(normalized, roots)
        if places is not None:
            return normalized, places

    for fam in _MINT_FAMILIES:
        places = _find_places_dir(fam, roots)
        if places is not None:
            return fam, places

    return None, None


def _dominant_hue_band_from_samples(samples: List[Tuple[float, float, float]]) -> Optional[Tuple[Tuple[float, float], float]]:
    """Compute dominant (±55°) OKLCH hue band and reference lightness from (L, C, H) samples."""
    if not samples:
        return None
    bins = [0.0] * 36
    for _l, c, h in samples:
        idx = int((h % 360.0) // 10.0) % 36
        bins[idx] += c
    best_idx = max(range(36), key=lambda i: bins[i])
    if bins[best_idx] <= 0.0:
        return None
    peak_center = best_idx * 10.0 + 5.0

    sin_sum = 0.0
    cos_sum = 0.0
    l_num = 0.0
    w_sum = 0.0
    for l_val, c_val, h_val in samples:
        diff = abs(((h_val - peak_center + 180.0) % 360.0) - 180.0)
        if diff <= 25.0:
            rad = math.radians(h_val)
            sin_sum += math.sin(rad) * c_val
            cos_sum += math.cos(rad) * c_val
            l_num += l_val * c_val
            w_sum += c_val

    if w_sum <= 0.0:
        return None
    dominant_h = math.degrees(math.atan2(sin_sum, cos_sum)) % 360.0
    ref_l = max(0.25, min(0.85, l_num / w_sum))
    low = (dominant_h - _NON_MINT_HUE_HALF_WIDTH) % 360.0
    high = (dominant_h + _NON_MINT_HUE_HALF_WIDTH) % 360.0
    return (low, high), ref_l


def _detect_folder_hue_band(
    base_name: str,
    places_dirs: Path | Sequence[Path],
) -> Tuple[Tuple[float, float], float]:
    """Return (hue_band, ref_l) for Mint themes or auto-detect from non-Mint folder icons.

    When multiple inherited places/ directories are supplied (ordered parent -> child),
    each preferred size is checked child-first so e.g. Humanity-Dark can fall back to
    Humanity/places/48/folder.svg.
    """
    if _is_mint_theme(base_name):
        return _MINT_HUE_BAND, _MINT_REF_L

    search_dirs = [places_dirs] if isinstance(places_dirs, Path) else list(reversed(places_dirs))
    preferred_dirs = ("48", "64", "scalable", "32", "128", "24", "22", "16")
    for sub in preferred_dirs:
        for places_dir in search_dirs:
            sub_dir = places_dir / sub
            if not sub_dir.is_dir():
                continue
            png_rep = sub_dir / "folder.png"
            if png_rep.is_file():
                try:
                    with Image.open(png_rep) as im:
                        rgba = im.convert("RGBA")
                        if rgba.width > 64 or rgba.height > 64:
                            rgba.thumbnail((64, 64), getattr(Image, "Resampling", Image).NEAREST)
                        samples: List[Tuple[float, float, float]] = []
                        pixels = rgba.get_flattened_data() if hasattr(rgba, "get_flattened_data") else rgba.getdata()
                        for r, g, b, a in pixels:
                            if a < 128 or (r == g == b):
                                continue
                            l_val, c_val, h_val = rgb_to_oklch((r, g, b))
                            if c_val >= 0.04:
                                samples.append((l_val, c_val, h_val))
                        detected = _dominant_hue_band_from_samples(samples)
                        if detected is not None:
                            return detected
                except OSError:
                    pass
            svg_rep = sub_dir / "folder.svg"
            if svg_rep.is_file():
                try:
                    text = svg_rep.read_text(encoding="utf-8", errors="ignore")
                    samples = []
                    for match in _SVG_COLOR_RE.finditer(text):
                        try:
                            rgb, alpha = _parse_svg_color(match.group(1))
                        except ValueError:
                            continue
                        if alpha < 0.5 or (rgb[0] == rgb[1] == rgb[2]):
                            continue
                        l_val, c_val, h_val = rgb_to_oklch(rgb)
                        if c_val >= 0.04:
                            samples.append((l_val, c_val, h_val))
                    detected = _dominant_hue_band_from_samples(samples)
                    if detected is not None:
                        return detected
                except OSError:
                    pass

    return _MINT_HUE_BAND, _MINT_REF_L


def _cache_root(ctx: TargetContext) -> Path:
    return getattr(ctx.paths, "cache_dir", None) or (ctx.paths.home / ".cache" / "pigmint")


def _icon_cache_key(
    base_name: str,
    places_dirs: Path | Sequence[Path],
    mtime_ns: int,
    palette: Palette,
    hue_band: Tuple[float, float] = _MINT_HUE_BAND,
    ref_l: float = _MINT_REF_L,
) -> str:
    if isinstance(places_dirs, Path):
        dirs_token = f"{places_dirs}:{mtime_ns}"
    else:
        parts: List[str] = []
        for p_dir in places_dirs:
            try:
                dir_mtime = p_dir.stat().st_mtime_ns
            except OSError:
                dir_mtime = 0
            parts.append(f"{p_dir}:{dir_mtime}")
        dirs_token = "|".join(parts)
    payload = "\x00".join(
        (
            _ICON_CACHE_VERSION,
            base_name,
            dirs_token,
            str(mtime_ns),
            f"{hue_band[0]:.2f}:{hue_band[1]:.2f}:{ref_l:.4f}",
            palette.folder_body,
            palette.folder_tab,
            palette.folder_symbol,
            palette.accent_hover,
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


def _recolor_rgb_in_band(
    rgb: RGB,
    body_lch: Tuple[float, float, float],
    hue_band: Tuple[float, float],
    ref_l: float,
) -> RGB:
    if rgb[0] == rgb[1] == rgb[2]:
        return rgb
    L_body, C_body, H_body = body_lch
    L, C, H = rgb_to_oklch(rgb)
    if _hue_in_band(H, hue_band) and C >= 0.025:
        new_L = max(0.14, min(0.92, L_body + (L - ref_l) * 0.85))
        scaled_C = C_body * (0.55 + 0.45 * min(1.3, C / 0.14))
        new_C = min(0.24, scaled_C) if C_body < 0.02 else max(0.02, min(0.24, scaled_C))
        return oklch_to_rgb((new_L, new_C, H_body))
    return rgb


def _recolor_folder_png(
    src_path: Path,
    dst_path: Path,
    palette: Palette,
    cache: Dict[RGB, RGB],
    *,
    body_lch: Optional[Tuple[float, float, float]] = None,
    hue_band: Tuple[float, float] = _MINT_HUE_BAND,
    ref_l: float = _MINT_REF_L,
    lock: Optional[threading.Lock] = None,
) -> None:
    """Recolor folder hues in a PNG icon while preserving exact alpha."""
    resolved_body_lch = (
        body_lch if body_lch is not None else rgb_to_oklch(hex_to_rgb(palette.folder_body))
    )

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
            if r == g == b:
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
            mapped = _recolor_rgb_in_band(key, resolved_body_lch, hue_band, ref_l)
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
            if r == g == b:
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


def _format_remapped_token(token: str, mapped: RGB) -> str:
    if token.startswith("#"):
        return rgb_to_hex(mapped)
    alpha_match = _RGBA_ALPHA_RE.match(token)
    if alpha_match:
        return f"rgba({mapped[0]}, {mapped[1]}, {mapped[2]}, {alpha_match.group(1)})"
    return f"rgb({mapped[0]}, {mapped[1]}, {mapped[2]})"


def _recolor_folder_svg(
    src_path: Path,
    dst_path: Path,
    palette: Palette,
    hue_band: Tuple[float, float] = _MINT_HUE_BAND,
    ref_l: float = _MINT_REF_L,
    cache: Optional[Dict[str, str]] = None,
    lock: Optional[threading.Lock] = None,
    *,
    body_lch: Optional[Tuple[float, float, float]] = None,
) -> None:
    """Recolor folder hues in an SVG icon while preserving id=, href=, and url() references."""
    content = src_path.read_text(encoding="utf-8", errors="ignore")
    resolved_body_lch = (
        body_lch if body_lch is not None else rgb_to_oklch(hex_to_rgb(palette.folder_body))
    )
    local_cache: Dict[str, str] = cache if cache is not None else {}

    tokens = list(dict.fromkeys(m.group(1) for m in _SVG_COLOR_RE.finditer(content)))
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    if not tokens:
        if src_path != dst_path:
            shutil.copy2(src_path, dst_path)
        return

    if lock is not None:
        with lock:
            resolved = {t: local_cache[t] for t in tokens if t in local_cache}
    else:
        resolved = {t: local_cache[t] for t in tokens if t in local_cache}

    computed: Dict[str, str] = {}
    for token in tokens:
        if token in resolved:
            continue
        try:
            rgb, _alpha = _parse_svg_color(token)
        except ValueError:
            resolved[token] = token
            computed[token] = token
            continue
        mapped = _recolor_rgb_in_band(rgb, resolved_body_lch, hue_band, ref_l)
        out_token = token if mapped == rgb else _format_remapped_token(token, mapped)
        resolved[token] = out_token
        computed[token] = out_token

    if computed:
        if lock is not None:
            with lock:
                local_cache.update(computed)
        else:
            local_cache.update(computed)

    if not any(resolved[t] != t for t in tokens):
        if src_path != dst_path:
            shutil.copy2(src_path, dst_path)
        return

    updated = _SVG_COLOR_RE.sub(lambda m: resolved[m.group(1)], content)
    dst_path.write_text(updated, encoding="utf-8")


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


def _dir_contains_svg(directory: Path) -> bool:
    if not directory.is_dir():
        return False
    try:
        with os.scandir(directory) as it:
            for entry in it:
                if entry.name.lower().endswith(".svg") and entry.is_file():
                    return True
    except OSError:
        return False
    return False


def _write_mint_index(
    stage_dir: Path,
    theme_name: str,
    subdirs: List[str],
    scalable: bool = False,
    base_name: str = "Mint-Y",
) -> None:
    effective_base = base_name or "Mint-Y"
    if effective_base == "Mint-Y":
        raw_inherits = ["Mint-Y", "Adwaita", "gnome", "hicolor"]
    elif effective_base == "Mint-X" or effective_base.startswith("Mint-X-"):
        raw_inherits = [effective_base, "Adwaita", "gnome", "hicolor"]
    else:
        raw_inherits = [effective_base, "Mint-Y", "Adwaita", "gnome", "hicolor"]

    seen_inh: Set[str] = set()
    inherits: List[str] = []
    for item in raw_inherits:
        if item and item not in seen_inh:
            seen_inh.add(item)
            inherits.append(item)

    lines = [
        "[Icon Theme]",
        f"Name={theme_name}",
        f"Comment=Pigmint dynamic folder icons inheriting {effective_base}",
        f"Inherits={','.join(inherits)}",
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
            if _dir_contains_svg(stage_dir / d):
                entry_lines = [f"[{d}]", f"Size={base_size}"]
                if scale > 1:
                    entry_lines.append(f"Scale={scale}")
                entry_lines.extend(["MinSize=8", "MaxSize=512", "Context=Places", "Type=Scalable", ""])
                lines.extend(entry_lines)
            else:
                lines.extend([f"[{d}]", f"Size={base_size}", f"Scale={scale}", "Context=Places", "Type=Fixed", ""])

    (stage_dir / "index.theme").write_text("\n".join(lines), encoding="utf-8")


def apply_icons(ctx: TargetContext) -> TargetResult:
    """Build dual-slot Pigmint icon theme and set icon-theme gsettings."""
    base_name, places_src = _resolve_icon_base(ctx)
    if ctx.dry_run:
        source_label = base_name or "SVG fallback"
        return TargetResult(
            name="icons",
            status="applied",
            message=f"Would generate {ctx.icon_theme_name} from {source_label} (folder {ctx.palette.folder_body})",
        )

    icons_dir = ctx.paths.icons_dir
    icons_dir.mkdir(parents=True, exist_ok=True)
    target_dir = icons_dir / ctx.icon_theme_name
    stage_dir = icons_dir / f".{ctx.icon_theme_name}.staging"
    if stage_dir.exists():
        shutil.rmtree(stage_dir)
    stage_dir.mkdir(parents=True, exist_ok=True)

    png_cache: Dict[RGB, RGB] = {}
    svg_cache: Dict[str, str] = {}
    subdirs: List[str] = []

    try:
        if base_name is not None and places_src is not None and places_src.is_dir():
            roots = _search_roots(ctx.system_icons_dir, home=ctx.paths.home, icons_dir=ctx.paths.icons_dir)
            places_dirs = _collect_inherited_places_dirs(base_name, roots)
            if not places_dirs:
                places_dirs = [places_src]
            hue_band, ref_l = _detect_folder_hue_band(base_name, places_dirs)
            mtimes: List[int] = []
            for p_dir in places_dirs:
                try:
                    mtimes.append(p_dir.stat().st_mtime_ns)
                except OSError:
                    pass
            src_mtime_ns = max(mtimes, default=0)
            icons_cache_dir = _cache_root(ctx) / "icons"
            cache_key = _icon_cache_key(base_name, places_dirs, src_mtime_ns, ctx.palette, hue_band, ref_l)

            cache_hit = False
            cache_entry = icons_cache_dir / cache_key
            if cache_entry.is_dir():
                try:
                    _materialize_tree(
                        cache_entry,
                        stage_dir,
                        exclude_names=_EXCLUDED_ICON_CACHE_FILES,
                        hardlink=True,
                    )
                    cache_hit = True
                    try:
                        os.utime(cache_entry, None)
                        _evict_lru_cache(icons_cache_dir, _MAX_CACHED_ICONS, keep_name=cache_key)
                    except OSError:
                        pass
                except OSError:
                    if stage_dir.exists():
                        shutil.rmtree(stage_dir, ignore_errors=True)
                    stage_dir.mkdir(parents=True, exist_ok=True)
                    cache_hit = False

            if cache_hit:
                places_dir = stage_dir / "places"
                if places_dir.is_dir():
                    subdirs = [f"places/{d.name}" for d in sorted(places_dir.iterdir()) if d.is_dir()]
            else:
                merged_entries: Dict[str, Dict[str, Path]] = {}
                for p_dir in places_dirs:
                    for size_dir in sorted(p_dir.iterdir()):
                        if not size_dir.is_dir():
                            continue
                        bucket = merged_entries.setdefault(size_dir.name, {})
                        for entry in sorted(size_dir.iterdir()):
                            bucket[entry.name] = entry

                tasks: List[Tuple[str, Path, Path]] = []
                symlinks: List[Tuple[Path, str]] = []
                for size_name in sorted(merged_entries):
                    rel_sub = f"places/{size_name}"
                    out_sub = stage_dir / rel_sub
                    out_sub.mkdir(parents=True, exist_ok=True)
                    subdirs.append(rel_sub)

                    is_symbolic_dir = size_name == "symbolic"
                    for entry_name, entry in sorted(merged_entries[size_name].items()):
                        dst = out_sub / entry_name
                        if entry.is_symlink():
                            link_target = os.readlink(entry)
                            if "/" not in link_target:
                                symlinks.append((dst, link_target))
                                continue
                            try:
                                resolved = entry.resolve()
                            except OSError:
                                continue
                            if not resolved.is_file():
                                continue
                            src_entry = resolved
                        elif entry.is_file():
                            src_entry = entry
                        else:
                            continue

                        suffix = src_entry.suffix.lower()
                        if (
                            not is_symbolic_dir
                            and suffix == ".png"
                            and not entry_name.lower().endswith("-symbolic.png")
                            and not src_entry.name.lower().endswith("-symbolic.png")
                        ):
                            tasks.append(("png", src_entry, dst))
                        elif (
                            not is_symbolic_dir
                            and suffix == ".svg"
                            and not entry_name.lower().endswith("-symbolic.svg")
                            and not src_entry.name.lower().endswith("-symbolic.svg")
                        ):
                            tasks.append(("svg", src_entry, dst))
                        else:
                            shutil.copy2(src_entry, dst)

                if tasks:
                    body_lch = rgb_to_oklch(hex_to_rgb(ctx.palette.folder_body))
                    png_lock = threading.Lock()
                    svg_lock = threading.Lock()
                    max_workers = min(8, max(2, os.cpu_count() or 4))

                    def _process_icon(task: Tuple[str, Path, Path]) -> None:
                        kind, src_p, dst_p = task
                        if kind == "png":
                            _recolor_folder_png(
                                src_p,
                                dst_p,
                                ctx.palette,
                                png_cache,
                                body_lch=body_lch,
                                hue_band=hue_band,
                                ref_l=ref_l,
                                lock=png_lock,
                            )
                        else:
                            _recolor_folder_svg(
                                src_p,
                                dst_p,
                                ctx.palette,
                                hue_band,
                                ref_l,
                                svg_cache,
                                svg_lock,
                                body_lch=body_lch,
                            )

                    with ThreadPoolExecutor(max_workers=max_workers) as pool:
                        list(pool.map(_process_icon, tasks))

                for dst, link_target in symlinks:
                    if not dst.exists() and not dst.is_symlink():
                        os.symlink(link_target, dst)

                _save_tree_to_cache(
                    stage_dir,
                    icons_cache_dir,
                    cache_key,
                    exclude_names=_EXCLUDED_ICON_CACHE_FILES,
                    max_entries=_MAX_CACHED_ICONS,
                )

            _write_mint_index(stage_dir, ctx.icon_theme_name, subdirs, scalable=False, base_name=base_name)
        else:
            out_sub = stage_dir / "scalable" / "places"
            out_sub.mkdir(parents=True, exist_ok=True)
            for name in _FALLBACK_ICON_NAMES:
                sym = "home" if "home" in name else "music" if "music" in name else "docs" if "doc" in name else ""
                (out_sub / f"{name}.svg").write_text(_folder_svg(ctx.palette, sym), encoding="utf-8")
            subdirs = ["scalable/places"]
            _write_mint_index(stage_dir, ctx.icon_theme_name, subdirs, scalable=True, base_name="Mint-Y")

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
            try:
                subprocess.run(
                    [cache_bin, "-f", "-q", "-t", str(target_dir)],
                    capture_output=True,
                    timeout=15,
                    check=False,
                )
            except (OSError, subprocess.SubprocessError):
                pass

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

    source_label = base_name or "SVG fallback"
    return TargetResult(
        name="icons",
        status="applied",
        message=f"Activated {ctx.icon_theme_name} from {source_label} (folder {ctx.palette.folder_body})",
        files_written=[str(target_dir)],
    )
