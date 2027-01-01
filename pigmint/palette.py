"""OKLab median-cut + k-means++ wallpaper palette extraction and theme palette construction."""

from __future__ import annotations

import json
import math
import threading
from collections import OrderedDict
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10 (Linux Mint 21)
    import tomli as tomllib  # type: ignore[no-redef]

from PIL import Image, ImageOps

from pigmint.oklab import (
    OKLab,
    RGB,
    adjust_chroma,
    adjust_lightness,
    contrast_ratio,
    ensure_contrast,
    hex_to_rgb,
    mix_oklab,
    oklab_to_rgb,
    oklch_to_rgb,
    pick_on_color,
    relative_luminance,
    rgb_to_hex,
    rgb_to_oklab,
    rgb_to_oklch,
    shift_hue,
)

EXTRACT_MODES: Tuple[str, ...] = (
    "auto",
    "vibrant",
    "pastel",
    "muted",
    "material",
    "monochrome",
    "analogous",
    "complementary",
    "triadic",
)

# Canonical ANSI semantic hue targets in OKLCH degrees
_SEMANTIC_HUES: Dict[str, float] = {
    "red": 25.0,
    "orange": 52.0,
    "yellow": 92.0,
    "green": 145.0,
    "cyan": 196.0,
    "blue": 255.0,
    "magenta": 318.0,
    "brown": 58.0,
}


@dataclass
class Palette:
    """Complete color palette for Omarchy-compatible templates and Linux Mint UI surfaces."""

    mode: str  # "dark" | "light"
    extract_mode: str
    wallpaper: str
    surface_tint: float
    saturation: float

    # Core accents & interaction tokens
    accent: str
    secondary: str
    tertiary: str
    accent_hover: str
    accent_active: str
    on_accent: str
    selection: str
    selection_background: str
    selection_foreground: str
    cursor: str
    muted: str

    # Background / foreground hierarchy (Omarchy compatible)
    background: str
    dark_background: str
    darker_background: str
    lighter_background: str
    foreground: str
    dark_foreground: str
    light_foreground: str
    bright_foreground: str

    # Linux Mint UI surface elevation tokens
    panel_bg: str
    header_bg: str
    window_bg: str
    view_bg: str
    sidebar_bg: str
    card_bg: str
    dialog_bg: str
    border: str
    folder_body: str
    folder_tab: str
    folder_symbol: str

    # Semantic tokens
    red: str
    yellow: str
    orange: str
    green: str
    cyan: str
    blue: str
    magenta: str
    brown: str
    bright_red: str
    bright_yellow: str
    bright_green: str
    bright_cyan: str
    bright_blue: str
    bright_magenta: str

    # 16 ANSI terminal colors
    color0: str
    color1: str
    color2: str
    color3: str
    color4: str
    color5: str
    color6: str
    color7: str
    color8: str
    color9: str
    color10: str
    color11: str
    color12: str
    color13: str
    color14: str
    color15: str

    # Metadata & raw extracted dominant swatches
    extracted_swatches: List[str] = field(default_factory=list)
    fg_bg_contrast: float = 0.0
    on_accent_contrast: float = 0.0
    hue_shift: float = 0.0

    def to_dict(self) -> Dict[str, object]:
        """Return a flat dictionary suitable for template rendering."""
        data = asdict(self)
        data["is_dark"] = "true" if self.mode == "dark" else "false"
        return data

    def to_json(self) -> str:
        """Serialize palette to pretty JSON."""
        return json.dumps(asdict(self), indent=2) + "\n"

    def to_colors_toml(self) -> str:
        """Serialize palette to Omarchy-compatible colors.toml format."""
        def q(value: object) -> str:
            return json.dumps(str(value))

        lines = [
            f"mode = {q(self.mode)}",
            f"extract_mode = {q(self.extract_mode)}",
            f"wallpaper = {q(self.wallpaper)}",
            f"surface_tint = {self.surface_tint:.3f}",
            f"saturation = {self.saturation:.3f}",
            f"hue_shift = {self.hue_shift:.3f}",
            "",
            f"accent = {q(self.accent)}",
            f"secondary = {q(self.secondary)}",
            f"tertiary = {q(self.tertiary)}",
            f"accent_hover = {q(self.accent_hover)}",
            f"accent_active = {q(self.accent_active)}",
            f"on_accent = {q(self.on_accent)}",
            f"selection = {q(self.selection)}",
            f"selection_background = {q(self.selection_background)}",
            f"selection_foreground = {q(self.selection_foreground)}",
            f"cursor = {q(self.cursor)}",
            f"muted = {q(self.muted)}",
            "",
            f"background = {q(self.background)}",
            f"dark_background = {q(self.dark_background)}",
            f"darker_background = {q(self.darker_background)}",
            f"lighter_background = {q(self.lighter_background)}",
            f"foreground = {q(self.foreground)}",
            f"dark_foreground = {q(self.dark_foreground)}",
            f"light_foreground = {q(self.light_foreground)}",
            f"bright_foreground = {q(self.bright_foreground)}",
            "",
            f"panel_bg = {q(self.panel_bg)}",
            f"header_bg = {q(self.header_bg)}",
            f"window_bg = {q(self.window_bg)}",
            f"view_bg = {q(self.view_bg)}",
            f"sidebar_bg = {q(self.sidebar_bg)}",
            f"card_bg = {q(self.card_bg)}",
            f"dialog_bg = {q(self.dialog_bg)}",
            f"border = {q(self.border)}",
            f"folder_body = {q(self.folder_body)}",
            f"folder_tab = {q(self.folder_tab)}",
            f"folder_symbol = {q(self.folder_symbol)}",
            "",
            f"red = {q(self.red)}",
            f"yellow = {q(self.yellow)}",
            f"orange = {q(self.orange)}",
            f"green = {q(self.green)}",
            f"cyan = {q(self.cyan)}",
            f"blue = {q(self.blue)}",
            f"magenta = {q(self.magenta)}",
            f"brown = {q(self.brown)}",
            f"bright_red = {q(self.bright_red)}",
            f"bright_yellow = {q(self.bright_yellow)}",
            f"bright_green = {q(self.bright_green)}",
            f"bright_cyan = {q(self.bright_cyan)}",
            f"bright_blue = {q(self.bright_blue)}",
            f"bright_magenta = {q(self.bright_magenta)}",
            "",
        ]
        for idx in range(16):
            lines.append(f"color{idx} = {q(getattr(self, f'color{idx}'))}")
        return "\n".join(lines) + "\n"

    @classmethod
    def from_colors_toml(cls, text: str) -> "Palette":
        """Load a Palette from a Pigmint or minimal upstream Omarchy colors.toml string."""
        raw = tomllib.loads(text)
        if not isinstance(raw, dict):
            raise ValueError("Invalid colors.toml: expected a TOML table")
        required = ("accent", "background", "foreground")
        missing = [key for key in required if key not in raw]
        if missing:
            raise ValueError(f"Invalid colors.toml: missing {', '.join(missing)}")
        for key in required:
            if not isinstance(raw[key], str):
                raise ValueError(f"Invalid colors.toml: {key} must be a string")

        accent = rgb_to_hex(hex_to_rgb(raw["accent"]))
        background = rgb_to_hex(hex_to_rgb(raw["background"]))
        foreground = rgb_to_hex(hex_to_rgb(raw["foreground"]))

        raw_mode = raw.get("mode")
        if isinstance(raw_mode, str) and raw_mode.strip().lower() in ("dark", "light"):
            mode = raw_mode.strip().lower()
        else:
            mode = "light" if relative_luminance(hex_to_rgb(background)) >= 0.35 else "dark"

        return _palette_from_explicit_theme(
            raw=raw,
            accent=accent,
            background=background,
            foreground=foreground,
            mode=mode,
        )


@dataclass
class _WeightedSample:
    lab: OKLab
    rgb: RGB
    weight: float
    chroma: float


_MAX_SAMPLES = 16384
_CLUSTER_CACHE_MAX = 16
_CLUSTER_CACHE_LOCK = threading.Lock()
_CLUSTER_CACHE: "OrderedDict[Tuple[str, int, int], Tuple[float, List[Tuple[OKLab, float, float]]]]" = OrderedDict()


def _image_pixels(img: Image.Image) -> list:
    """Return a flat list of pixel values across Pillow versions."""
    return list(img.get_flattened_data() if hasattr(img, "get_flattened_data") else img.getdata())


def _sample_image(image_path: str | Path, max_dim: int = 160) -> Tuple[List[_WeightedSample], float]:
    """Load an image via Pillow, downsample, and convert pixels into weighted OKLab samples."""
    path = Path(image_path)
    if not path.is_file():
        raise FileNotFoundError(f"Wallpaper image not found: {path}")

    with Image.open(path) as img:
        is_jpeg = img.format == "JPEG"
        if is_jpeg:
            # Let libjpeg decode directly at reduced scale instead of allocating a full 4K/8K RGB buffer.
            img.draft("RGB", (max_dim, max_dim))
        orientation = 1
        try:
            exif = img.getexif()
            if exif:
                orientation = int(exif.get(0x0112, 1))
        except Exception:
            orientation = 1
        if orientation != 1:
            img = ImageOps.exif_transpose(img)
        # Fast C integer box-decimation for large images before bilinear thumbnail.
        w, h = img.size
        if max(w, h) >= max_dim * 2 and img.mode not in ("P", "1"):
            factor = max(1, min(w, h) // max_dim)
            if factor >= 2:
                img = img.reduce(factor)
        # Downscale in the original mode BEFORE converting to RGB to avoid huge memory/CPU spikes.
        img.thumbnail((max_dim, max_dim), getattr(Image, "Resampling", Image).BILINEAR)

        has_alpha = img.mode in ("RGBA", "LA", "PA") or (
            img.mode == "P" and "transparency" in img.info
        )
        if has_alpha:
            rgba = img.convert("RGBA")
            pixels = [(r, g, b) for (r, g, b, alpha) in _image_pixels(rgba) if alpha >= 128]
            if not pixels:
                # Fully transparent image: composite onto neutral gray so extraction still succeeds.
                backdrop = Image.new("RGBA", rgba.size, (128, 128, 128, 255))
                composited = Image.alpha_composite(backdrop, rgba).convert("RGB")
                pixels = _image_pixels(composited)
        else:
            rgb_img = img.convert("RGB")
            pixels = _image_pixels(rgb_img)

    if not pixels:
        raise ValueError(f"Image has no pixels: {path}")

    if len(pixels) > _MAX_SAMPLES:
        stride = len(pixels) / _MAX_SAMPLES
        pixels = [pixels[int(i * stride)] for i in range(_MAX_SAMPLES)]

    samples: List[_WeightedSample] = []
    lightness_sum = 0.0
    for rgb in pixels:
        L, a, b = rgb_to_oklab(rgb)
        lightness_sum += L
        C = math.hypot(a, b)
        # De-emphasize extreme near-black / near-white noise while boosting saturated focal colors
        extremity = 1.0
        if L < 0.08 or L > 0.96:
            extremity = 0.25
        weight = extremity * (0.35 + min(1.0, C * 6.5) ** 1.4 * 2.4)
        samples.append(_WeightedSample(lab=(L, a, b), rgb=rgb, weight=weight, chroma=C))

    mean_L = lightness_sum / len(pixels)
    return samples, mean_L


def _extract_clusters_cached(abs_wallpaper: str) -> Tuple[float, List[Tuple[OKLab, float, float]]]:
    """Return cached (mean_L, clusters) where each cluster is (lab, chroma_weight, area_count)."""
    path = Path(abs_wallpaper)
    try:
        st = path.stat()
    except OSError as exc:
        raise FileNotFoundError(f"Wallpaper image not found: {path}") from exc
    if not path.is_file():
        raise FileNotFoundError(f"Wallpaper image not found: {path}")

    key = (abs_wallpaper, st.st_mtime_ns, st.st_size)
    with _CLUSTER_CACHE_LOCK:
        cached = _CLUSTER_CACHE.get(key)
        if cached is not None:
            _CLUSTER_CACHE.move_to_end(key)
            return cached[0], list(cached[1])

    samples, mean_L = _sample_image(abs_wallpaper)
    clusters = _median_cut_oklab(samples, target_clusters=16)

    with _CLUSTER_CACHE_LOCK:
        _CLUSTER_CACHE[key] = (mean_L, list(clusters))
        _CLUSTER_CACHE.move_to_end(key)
        while len(_CLUSTER_CACHE) > _CLUSTER_CACHE_MAX:
            _CLUSTER_CACHE.popitem(last=False)

    return mean_L, list(clusters)


def _median_cut_oklab(samples: List[_WeightedSample], target_clusters: int = 16) -> List[Tuple[OKLab, float, float]]:
    """Run weighted OKLab median-cut quantization returning [(center_lab, total_weight, area_count)]."""
    if not samples:
        return [((0.5, 0.0, 0.0), 1.0, 1.0)]

    buckets: List[List[_WeightedSample]] = [samples]

    while len(buckets) < target_clusters:
        # Pick bucket with largest weighted spread
        best_idx = -1
        best_score = -1.0
        best_axis = 0
        for idx, bucket in enumerate(buckets):
            if len(bucket) < 2:
                continue
            Ls = [s.lab[0] for s in bucket]
            as_ = [s.lab[1] for s in bucket]
            bs = [s.lab[2] for s in bucket]
            ranges = (max(Ls) - min(Ls), max(as_) - min(as_), max(bs) - min(bs))
            axis = max(range(3), key=lambda k: ranges[k])
            total_w = sum(s.weight for s in bucket)
            score = ranges[axis] * math.sqrt(total_w)
            if score > best_score:
                best_score = score
                best_idx = idx
                best_axis = axis

        if best_idx < 0 or best_score <= 1e-6:
            break

        bucket = buckets.pop(best_idx)
        bucket.sort(key=lambda s: s.lab[best_axis])
        half_w = sum(s.weight for s in bucket) * 0.5
        acc = 0.0
        split_at = len(bucket) // 2
        for i, s in enumerate(bucket):
            acc += s.weight
            if acc >= half_w and 0 < i < len(bucket):
                split_at = i
                break
        if split_at == 0:
            split_at = 1
        buckets.append(bucket[:split_at])
        buckets.append(bucket[split_at:])

    # 3 iterations of k-means refinement for crisp perceptual centroids
    centers: List[OKLab] = []
    for bucket in buckets:
        tw = sum(s.weight for s in bucket) or 1.0
        centers.append(
            (
                sum(s.lab[0] * s.weight for s in bucket) / tw,
                sum(s.lab[1] * s.weight for s in bucket) / tw,
                sum(s.lab[2] * s.weight for s in bucket) / tw,
            )
        )

    # Subsample up to 2400 pixels for fast k-means refinement
    step = max(1, len(samples) // 2400)
    k_samples = samples[::step]
    final_weights = [0.0] * len(centers)
    final_areas = [0.0] * len(centers)

    for _ in range(3):
        sums = [(0.0, 0.0, 0.0) for _ in centers]
        weights = [0.0 for _ in centers]
        areas = [0.0 for _ in centers]
        for s in k_samples:
            L, a, b = s.lab
            best_c = 0
            best_d = 1e9
            for ci, (cL, ca, cb) in enumerate(centers):
                d = (L - cL) ** 2 + (a - ca) ** 2 + (b - cb) ** 2
                if d < best_d:
                    best_d = d
                    best_c = ci
            w = s.weight
            weights[best_c] += w
            areas[best_c] += 1.0
            prev = sums[best_c]
            sums[best_c] = (prev[0] + L * w, prev[1] + a * w, prev[2] + b * w)
        new_centers: List[OKLab] = []
        for ci, c in enumerate(centers):
            if weights[ci] > 1e-6:
                w = weights[ci]
                new_centers.append((sums[ci][0] / w, sums[ci][1] / w, sums[ci][2] / w))
            else:
                new_centers.append(c)
        centers = new_centers
        final_weights = weights
        final_areas = areas

    pairs = list(zip(centers, final_weights, final_areas))
    pairs.sort(key=lambda item: item[1], reverse=True)
    return pairs


def _hue_dist(h1: float, h2: float) -> float:
    d = abs((h1 - h2) % 360.0)
    return min(d, 360.0 - d)


def _select_ambient_backdrop(clusters: List[Tuple[OKLab, float, float]], is_dark: bool) -> str:
    """Pick the wallpaper's dominant atmospheric backdrop cluster via hue-cohesive area scoring.

    Smooth sky/mist gradients are often split into 4-6 separate median-cut buckets while a single
    flat shadow or muddy dirt patch stays in one bucket. Aggregating neighbor area within 36°
    hue and 0.24 lightness lets cohesive atmospheric regions (e.g. emerald mist, alpine blue sky,
    twilight clouds) win over fragmented dark silhouettes.
    """
    if not clusters:
        return "#1e2030" if is_dark else "#f2f4f8"

    lch_list: List[Tuple[float, float, float, float]] = []
    for (L, a, b), _w, area in clusters:
        C = math.hypot(a, b)
        H = (math.degrees(math.atan2(b, a))) % 360.0
        lch_list.append((L, C, H, area))

    has_chromatic_atmosphere = any(
        (0.15 <= L <= 0.62 if is_dark else 0.42 <= L <= 0.92) and C >= 0.025
        for L, C, _H, _area in lch_list
    )

    def _backdrop_score(idx: int) -> float:
        L, C, H, area = lch_list[idx]
        # Aggregate nearby cohesive atmospheric clusters so split gradients reinforce each other
        cohesive_area = area
        for j, (Lj, Cj, Hj, areaj) in enumerate(lch_list):
            if j == idx:
                continue
            dl = abs(L - Lj)
            if dl > 0.24:
                continue
            if C >= 0.018 and Cj >= 0.018:
                dh = _hue_dist(H, Hj)
                if dh <= 36.0:
                    sim = (1.0 - dh / 36.0) * (1.0 - dl / 0.24)
                    cohesive_area += areaj * (0.65 * sim)
            elif C < 0.018 and Cj < 0.018:
                cohesive_area += areaj * (0.45 * (1.0 - dl / 0.24))

        # Prefer broad atmospheric regions over hyper-saturated neon/sun highlights
        calmness = 1.0 / (1.0 + max(0.0, C - 0.12) * 8.0)
        if is_dark:
            tone_fit = 1.0 if L <= 0.56 else max(0.18, 1.0 - (L - 0.56) * 1.8)
            # Down-weight flat black silhouettes when real colored atmosphere exists
            if has_chromatic_atmosphere and L < 0.17 and C < 0.015:
                tone_fit *= 0.32
            elif L < 0.08:
                tone_fit *= 0.45
            # Modest preference for atmospheric hue over muddy gray-brown rocks when both exist
            chroma_presence = 1.0 + min(0.55, C * 5.0)
        else:
            tone_fit = 1.0 if L >= 0.48 else max(0.20, 1.0 - (0.48 - L) * 1.7)
            chroma_presence = 1.0 + min(0.25, C * 2.5)
        return cohesive_area * calmness * tone_fit * chroma_presence

    best_idx = max(range(len(clusters)), key=_backdrop_score)
    return rgb_to_hex(oklab_to_rgb(clusters[best_idx][0]))


def _score_accent_cluster(
    lab: OKLab,
    weight: float,
    extract_mode: str,
    bg_lch: Optional[Tuple[float, float, float]] = None,
) -> float:
    L, a, b = lab
    C = math.hypot(a, b)
    H = (math.degrees(math.atan2(b, a))) % 360.0
    # Sublinear area weighting so small focal highlights (e.g. eclipse ring, neon sign, sunset glow)
    # aren't drowned out by huge dark/flat background regions.
    area_factor = max(weight, 1e-6) ** 0.42
    # Favor luminous focal colors over dark muddy background chunks
    lightness_fit = max(0.12, 1.0 - abs(L - 0.66) * 1.35)
    if L < 0.34:
        lightness_fit *= 0.35

    distinct_bonus = 1.0
    if bg_lch is not None:
        bg_L, _bg_C, bg_H = bg_lch
        hue_sep = _hue_dist(H, bg_H) / 180.0
        l_sep = min(1.0, abs(L - bg_L) / 0.45)
        distinct_bonus = 0.72 + 0.65 * hue_sep + 0.55 * l_sep

    if extract_mode == "vibrant":
        return area_factor * ((C + 0.008) ** 1.75) * lightness_fit * distinct_bonus
    if extract_mode == "pastel":
        return area_factor * ((C + 0.015) ** 1.05) * max(0.2, 1.0 - abs(L - 0.75) * 1.4) * distinct_bonus
    if extract_mode == "muted":
        return area_factor * math.sqrt(max(C, 0.01)) * lightness_fit * distinct_bonus
    return area_factor * ((C + 0.012) ** 1.45) * lightness_fit * distinct_bonus


def _warm_dark_yellow_hue(L: float, C: float, H: float) -> float:
    """Apply Bezold-Brücke hue warming so darkened yellows in light mode become rich antique gold
    instead of muddy olive-green (H ~ 84°-114° at L < 0.70)."""
    if L >= 0.70 or C < 0.03 or not (82.0 <= H <= 114.0):
        return H
    depth = min(1.0, (0.70 - L) / 0.24)
    # Taper smoothly at band edges (82° and 114°) so adjacent orange/green hues remain continuous
    edge = min((H - 82.0) / 10.0, (114.0 - H) / 12.0, 1.0)
    target_h = 74.0
    return H + (target_h - H) * (0.78 * depth * max(0.0, edge))


def _apply_extract_style(
    hex_color: str,
    extract_mode: str,
    saturation: float,
    is_dark: bool,
    *,
    achromatic_source: bool = False,
) -> str:
    """Shape an accent color according to the requested extraction mode & saturation."""
    L, C, H = rgb_to_oklch(hex_to_rgb(hex_color))

    # True monochrome/grayscale wallpapers (e.g. matte-black, B&W photography) have no hue in any
    # automatic extract mode — keep sleek titanium/graphite instead of magnifying 0.000 noise at H=0°
    # into phantom pink/burgundy.
    if achromatic_source:
        neutral_h = H if C >= 0.008 else 250.0
        neutral_c = min(0.012, max(0.006, C * 0.5 * saturation))
        neutral_l = 0.78 if is_dark else 0.36
        return rgb_to_hex(oklch_to_rgb((neutral_l, neutral_c, neutral_h)))

    C = max(0.03, C * saturation)

    if extract_mode == "vibrant":
        C = min(0.27, max(C * 1.25, 0.14))
        L = 0.69 if is_dark else 0.50
    elif extract_mode == "pastel":
        C = min(0.14, max(0.06, C * 0.75))
        L = 0.78 if is_dark else 0.58
    elif extract_mode == "muted":
        C = min(0.11, max(0.04, C * 0.62))
        L = 0.67 if is_dark else 0.46
    elif extract_mode == "material":
        C = min(0.20, max(0.10, C * 1.05))
        L = 0.68 if is_dark else 0.48
    elif extract_mode == "monochrome":
        C = min(0.028, max(0.008, C * 0.20))
        L = 0.76 if is_dark else 0.40
    else:
        min_c = 0.068 if C < 0.035 else 0.09
        C = min(0.23, max(min_c, C))
        # Keep dark accents above L=0.62 so mid-dark greens/blues avoid the 4.5:1 contrast saddle
        L = max(0.62, min(0.76, L)) if is_dark else max(0.38, min(0.54, L))

    if not is_dark:
        H = _warm_dark_yellow_hue(L, C, H)

    return rgb_to_hex(oklch_to_rgb((L, C, H)))


def _pick_harmonious_accents(
    primary: str,
    clusters: List[Tuple[OKLab, float]],
    extract_mode: str,
    saturation: float,
    is_dark: bool,
) -> Tuple[str, str, str]:
    """Select primary, secondary, tertiary accents using wallpaper clusters or color harmony."""
    L_p, C_p, H_p = rgb_to_oklch(hex_to_rgb(primary))

    if extract_mode == "monochrome":
        sec = rgb_to_hex(oklch_to_rgb((max(0.35, min(0.85, L_p + (0.08 if is_dark else -0.08))), C_p * 0.7, H_p)))
        ter = rgb_to_hex(oklch_to_rgb((max(0.35, min(0.85, L_p - (0.08 if is_dark else -0.08))), C_p * 0.5, H_p)))
        return primary, sec, ter
    if extract_mode == "analogous":
        return primary, shift_hue(primary, 32.0), shift_hue(primary, -32.0)
    if extract_mode == "complementary":
        return primary, shift_hue(primary, 180.0), shift_hue(primary, 30.0)
    if extract_mode == "triadic":
        return primary, shift_hue(primary, 120.0), shift_hue(primary, 240.0)

    # For image-driven modes, look for distinct vibrant clusters at least 28deg away
    candidates: List[str] = []
    for lab, _w in clusters:
        hex_c = rgb_to_hex(oklab_to_rgb(lab))
        _, c_c, h_c = rgb_to_oklch(hex_to_rgb(hex_c))
        if c_c < 0.035:
            continue
        if _hue_dist(h_c, H_p) >= 28.0 and all(
            _hue_dist(h_c, rgb_to_oklch(hex_to_rgb(prev))[2]) >= 28.0 for prev in candidates
        ):
            candidates.append(_apply_extract_style(hex_c, extract_mode, saturation, is_dark))
        if len(candidates) >= 2:
            break

    sec = candidates[0] if len(candidates) >= 1 else shift_hue(primary, 36.0)
    ter = candidates[1] if len(candidates) >= 2 else shift_hue(primary, -42.0)
    return primary, sec, ter


def _build_ansi_palette(
    accent: str,
    clusters: List[Tuple[OKLab, float]],
    background: str,
    foreground: str,
    dark_bg: str,
    lighter_bg: str,
    dark_fg: str,
    light_fg: str,
    bright_fg: str,
    is_dark: bool,
    saturation: float,
    extract_mode: str,
    ansi_chroma_ref: Optional[float] = None,
) -> Dict[str, str]:
    """Build harmonized, contrast-checked semantic + 16-color ANSI palette."""
    cluster_lch = [rgb_to_oklch(oklab_to_rgb(lab)) for lab, _ in clusters]
    _, C_acc, _ = rgb_to_oklch(hex_to_rgb(accent))
    ref_chroma = C_acc if ansi_chroma_ref is None else ansi_chroma_ref
    base_chroma = max(0.08, min(0.19, ref_chroma * 0.88 * saturation))
    if extract_mode == "monochrome" or (ref_chroma < 0.015 and extract_mode == "auto"):
        base_chroma = min(0.068, max(0.045, base_chroma * 0.55))
    elif extract_mode == "pastel":
        base_chroma = min(0.13, base_chroma * 0.8)
    elif extract_mode == "muted":
        base_chroma = min(0.10, base_chroma * 0.65)
    elif not is_dark:
        # Light themes need slightly richer chroma so syntax stays crisp & jewel-toned on cream/white
        base_chroma = max(0.105, min(0.19, base_chroma * 1.12))

    target_L = 0.74 if is_dark else 0.53
    bright_L = 0.82 if is_dark else 0.45
    min_ansi_contrast = 4.5

    semantics: Dict[str, str] = {}
    brights: Dict[str, str] = {}

    for name, canonical_h in _SEMANTIC_HUES.items():
        # Gently pull canonical hue toward nearby wallpaper cluster if one exists within 30 deg
        chosen_h = canonical_h
        for _, c_c, c_h in cluster_lch:
            if c_c >= 0.04 and _hue_dist(c_h, canonical_h) <= 28.0:
                # Blend 35% toward image hue so semantic meaning stays recognizable
                diff = ((c_h - canonical_h + 540.0) % 360.0) - 180.0
                chosen_h = (canonical_h + diff * 0.35) % 360.0
                break

        chroma = base_chroma * (0.58 if name == "brown" else 1.0)
        slot_h = _warm_dark_yellow_hue(target_L, chroma, chosen_h) if (not is_dark and name == "yellow") else chosen_h
        base_hex = rgb_to_hex(oklch_to_rgb((target_L, chroma, slot_h)))
        base_hex = ensure_contrast(base_hex, background, min_ratio=min_ansi_contrast, prefer_lighter=is_dark)
        semantics[name] = base_hex

        if name not in ("orange", "brown"):
            br_c = min(0.24, chroma * 1.15)
            br_h = _warm_dark_yellow_hue(bright_L, br_c, chosen_h) if (not is_dark and name == "yellow") else chosen_h
            br_hex = rgb_to_hex(oklch_to_rgb((bright_L, br_c, br_h)))
            br_hex = ensure_contrast(br_hex, background, min_ratio=min_ansi_contrast, prefer_lighter=is_dark)
            brights[f"bright_{name}"] = br_hex

    result: Dict[str, str] = {}
    result.update(semantics)
    result.update(brights)

    if is_dark:
        c0 = dark_bg
        c8 = ensure_contrast(mix_oklab(background, foreground, 0.45), background, min_ratio=2.8, prefer_lighter=True)
        c7 = ensure_contrast(dark_fg, background, min_ratio=4.5, prefer_lighter=True)
        c15 = ensure_contrast(bright_fg, background, min_ratio=4.5, prefer_lighter=True)
    else:
        c0 = foreground
        c8 = ensure_contrast(mix_oklab(background, foreground, 0.52), background, min_ratio=3.2, prefer_lighter=False)
        # Light terminals need dark white/bright-white ANSI slots to remain readable on the light background.
        c7 = ensure_contrast(dark_fg, background, min_ratio=4.5, prefer_lighter=False)
        c15 = ensure_contrast(foreground, background, min_ratio=4.5, prefer_lighter=False)

    result["color0"] = c0
    result["color1"] = semantics["red"]
    result["color2"] = semantics["green"]
    result["color3"] = semantics["yellow"]
    result["color4"] = semantics["blue"]
    result["color5"] = semantics["magenta"]
    result["color6"] = semantics["cyan"]
    result["color7"] = c7
    result["color8"] = c8
    result["color9"] = brights["bright_red"]
    result["color10"] = brights["bright_green"]
    result["color11"] = brights["bright_yellow"]
    result["color12"] = brights["bright_blue"]
    result["color13"] = brights["bright_magenta"]
    result["color14"] = brights["bright_cyan"]
    result["color15"] = c15
    return result


def _bounded_lightness_shift(
    base: str,
    companion: str,
    delta: float,
    min_ratio: float = 4.5,
) -> str:
    """Apply a lightness shift while preserving contrast with companion, clamping toward zero if needed."""
    target = adjust_lightness(base, delta)
    if contrast_ratio(companion, base) < min_ratio or contrast_ratio(companion, target) >= min_ratio:
        return target
    lo, hi = 0.0, 1.0
    best = base
    for _ in range(18):
        mid = 0.5 * (lo + hi)
        candidate = adjust_lightness(base, delta * mid)
        if contrast_ratio(companion, candidate) >= min_ratio:
            best = candidate
            lo = mid
        else:
            hi = mid
    return best


def _rotate_oklab_hue(lab: OKLab, degrees: float) -> OKLab:
    """Rotate an OKLab color's hue angle by degrees without altering lightness or chroma."""
    if abs(degrees) <= 1e-6:
        return lab
    L, a, b = lab
    rad = math.radians(degrees)
    cos_t = math.cos(rad)
    sin_t = math.sin(rad)
    return (L, a * cos_t - b * sin_t, a * sin_t + b * cos_t)


def _opt_hex(raw: Dict[str, object], key: str) -> Optional[str]:
    """Extract a normalized #rrggbb hex string from raw TOML data if present and valid."""
    val = raw.get(key)
    if not isinstance(val, str):
        return None
    stripped = val.strip()
    if not stripped:
        return None
    try:
        return rgb_to_hex(hex_to_rgb(stripped))
    except ValueError:
        return None


def _palette_from_explicit_theme(
    raw: Dict[str, object],
    accent: str,
    background: str,
    foreground: str,
    mode: str,
) -> Palette:
    """Construct a Palette from explicit colors (full Pigmint or minimal Omarchy colors.toml)."""
    is_dark = mode != "light"
    extract_mode = str(raw.get("extract_mode", "auto"))
    if extract_mode not in EXTRACT_MODES:
        extract_mode = "auto"
    wallpaper = str(raw.get("wallpaper", ""))
    surface_tint = max(0.0, min(1.0, float(raw.get("surface_tint", 0.45))))
    saturation = max(0.2, min(1.8, float(raw.get("saturation", 1.0))))
    hue_shift = max(-180.0, min(180.0, float(raw.get("hue_shift", 0.0))))

    window_bg = _opt_hex(raw, "window_bg") or background
    if is_dark:
        darker_background = _opt_hex(raw, "darker_background") or adjust_lightness(background, -0.065)
        dark_background = _opt_hex(raw, "dark_background") or adjust_lightness(background, -0.032)
        lighter_background = _opt_hex(raw, "lighter_background") or adjust_lightness(background, 0.060)
        panel_bg = _opt_hex(raw, "panel_bg") or adjust_lightness(background, -0.020)
        header_bg = _opt_hex(raw, "header_bg") or adjust_lightness(background, 0.016)
        view_bg = _opt_hex(raw, "view_bg") or adjust_lightness(background, -0.015)
        sidebar_bg = _opt_hex(raw, "sidebar_bg") or adjust_lightness(background, -0.010)
        card_bg = _opt_hex(raw, "card_bg") or adjust_lightness(background, 0.045)
        dialog_bg = _opt_hex(raw, "dialog_bg") or adjust_lightness(background, 0.068)
        border = _opt_hex(raw, "border") or adjust_lightness(background, 0.115)

        dark_foreground = _opt_hex(raw, "dark_foreground") or ensure_contrast(
            mix_oklab(background, foreground, 0.68), background, min_ratio=4.6, prefer_lighter=True
        )
        light_foreground = _opt_hex(raw, "light_foreground") or ensure_contrast(
            adjust_lightness(foreground, 0.04), background, min_ratio=9.0, prefer_lighter=True
        )
        bright_foreground = _opt_hex(raw, "bright_foreground") or ensure_contrast(
            "#f8fafc", background, min_ratio=10.0, prefer_lighter=True
        )
    else:
        darker_background = _opt_hex(raw, "darker_background") or adjust_lightness(background, -0.080)
        dark_background = _opt_hex(raw, "dark_background") or adjust_lightness(background, -0.040)
        lighter_background = _opt_hex(raw, "lighter_background") or adjust_lightness(background, 0.030)
        panel_bg = _opt_hex(raw, "panel_bg") or adjust_lightness(background, -0.028)
        header_bg = _opt_hex(raw, "header_bg") or adjust_lightness(background, -0.020)
        view_bg = _opt_hex(raw, "view_bg") or lighter_background
        sidebar_bg = _opt_hex(raw, "sidebar_bg") or adjust_lightness(background, -0.024)
        card_bg = _opt_hex(raw, "card_bg") or adjust_lightness(background, 0.022)
        dialog_bg = _opt_hex(raw, "dialog_bg") or lighter_background
        border = _opt_hex(raw, "border") or adjust_lightness(background, -0.130)

        dark_foreground = _opt_hex(raw, "dark_foreground") or ensure_contrast(
            mix_oklab(background, foreground, 0.68), background, min_ratio=4.6, prefer_lighter=False
        )
        light_foreground = _opt_hex(raw, "light_foreground") or ensure_contrast(
            adjust_lightness(foreground, -0.04), background, min_ratio=9.0, prefer_lighter=False
        )
        bright_foreground = _opt_hex(raw, "bright_foreground") or ensure_contrast(
            "#0b0d12", background, min_ratio=10.0, prefer_lighter=False
        )

    on_accent = _opt_hex(raw, "on_accent") or pick_on_color(accent, min_ratio=4.5)
    accent_hover = _opt_hex(raw, "accent_hover") or _bounded_lightness_shift(
        accent, on_accent, 0.06 if is_dark else -0.06, min_ratio=4.5
    )
    accent_active = _opt_hex(raw, "accent_active") or _bounded_lightness_shift(
        accent, on_accent, -0.06 if is_dark else -0.11, min_ratio=4.5
    )

    explicit_muted = _opt_hex(raw, "muted")
    if explicit_muted is not None:
        muted = explicit_muted
    else:
        muted = mix_oklab(background, foreground, 0.45)
        muted = ensure_contrast(muted, background, min_ratio=4.5, prefer_lighter=is_dark)
        muted = ensure_contrast(muted, card_bg, min_ratio=4.5, prefer_lighter=is_dark)
        muted = ensure_contrast(muted, background, min_ratio=4.5, prefer_lighter=is_dark)

    selection = _opt_hex(raw, "selection") or mix_oklab(background, accent, 0.28 if is_dark else 0.22)
    selection_background = _opt_hex(raw, "selection_background") or accent
    selection_foreground = _opt_hex(raw, "selection_foreground") or (
        on_accent if selection_background == accent else pick_on_color(selection_background, min_ratio=4.5)
    )
    cursor = _opt_hex(raw, "cursor") or accent

    L_acc, C_a, H_a = rgb_to_oklch(hex_to_rgb(accent))
    derived_folder_body = rgb_to_hex(
        oklch_to_rgb((max(0.50, min(0.72, L_acc)), min(0.20, max(0.06, C_a * 0.92)), H_a))
    )
    folder_body = _opt_hex(raw, "folder_body") or derived_folder_body
    folder_tab = _opt_hex(raw, "folder_tab") or adjust_lightness(folder_body, -0.11)
    folder_symbol = _opt_hex(raw, "folder_symbol") or adjust_lightness(folder_body, -0.24)

    derived_ansi = _build_ansi_palette(
        accent=accent,
        clusters=[],
        background=background,
        foreground=foreground,
        dark_bg=dark_background,
        lighter_bg=lighter_background,
        dark_fg=dark_foreground,
        light_fg=light_foreground,
        bright_fg=bright_foreground,
        is_dark=is_dark,
        saturation=saturation,
        extract_mode=extract_mode,
    )

    colors: Dict[str, str] = {}
    for idx in range(16):
        key = f"color{idx}"
        colors[key] = _opt_hex(raw, key) or derived_ansi[key]

    red = _opt_hex(raw, "red") or colors["color1"]
    green = _opt_hex(raw, "green") or colors["color2"]
    yellow = _opt_hex(raw, "yellow") or colors["color3"]
    blue = _opt_hex(raw, "blue") or colors["color4"]
    magenta = _opt_hex(raw, "magenta") or colors["color5"]
    cyan = _opt_hex(raw, "cyan") or colors["color6"]
    orange = _opt_hex(raw, "orange") or mix_oklab(red, yellow, 0.45)
    brown = _opt_hex(raw, "brown") or derived_ansi["brown"]
    bright_red = _opt_hex(raw, "bright_red") or colors["color9"]
    bright_green = _opt_hex(raw, "bright_green") or colors["color10"]
    bright_yellow = _opt_hex(raw, "bright_yellow") or colors["color11"]
    bright_blue = _opt_hex(raw, "bright_blue") or colors["color12"]
    bright_magenta = _opt_hex(raw, "bright_magenta") or colors["color13"]
    bright_cyan = _opt_hex(raw, "bright_cyan") or colors["color14"]

    # Derive secondary and tertiary from distinct chromatic ANSI slots when absent
    explicit_secondary = _opt_hex(raw, "secondary")
    explicit_tertiary = _opt_hex(raw, "tertiary")
    if explicit_secondary is None or explicit_tertiary is None:
        picked: List[str] = []
        pool = [colors[f"color{i}"] for i in (5, 6, 2, 3, 4, 1, 13, 14, 10, 11, 12, 9)]
        if explicit_secondary is not None:
            picked.append(explicit_secondary)
        for cand in pool:
            _, c_cand, h_cand = rgb_to_oklch(hex_to_rgb(cand))
            if c_cand < 0.035:
                continue
            if _hue_dist(h_cand, H_a) < 25.0:
                continue
            if any(_hue_dist(h_cand, rgb_to_oklch(hex_to_rgb(prev))[2]) < 25.0 for prev in picked):
                continue
            picked.append(ensure_contrast(cand, background, min_ratio=3.2, prefer_lighter=is_dark))
            if len(picked) >= 2:
                break
        secondary = explicit_secondary or (
            picked[0] if len(picked) >= 1 else ensure_contrast(shift_hue(accent, 36.0), background, min_ratio=3.2, prefer_lighter=is_dark)
        )
        tertiary = explicit_tertiary or (
            picked[1] if len(picked) >= 2 else ensure_contrast(shift_hue(accent, -42.0), background, min_ratio=3.2, prefer_lighter=is_dark)
        )
    else:
        secondary = explicit_secondary
        tertiary = explicit_tertiary

    return Palette(
        mode="dark" if is_dark else "light",
        extract_mode=extract_mode,
        wallpaper=wallpaper,
        surface_tint=round(surface_tint, 3),
        saturation=round(saturation, 3),
        hue_shift=round(hue_shift, 3),
        accent=accent,
        secondary=secondary,
        tertiary=tertiary,
        accent_hover=accent_hover,
        accent_active=accent_active,
        on_accent=on_accent,
        selection=selection,
        selection_background=selection_background,
        selection_foreground=selection_foreground,
        cursor=cursor,
        muted=muted,
        background=background,
        dark_background=dark_background,
        darker_background=darker_background,
        lighter_background=lighter_background,
        foreground=foreground,
        dark_foreground=dark_foreground,
        light_foreground=light_foreground,
        bright_foreground=bright_foreground,
        panel_bg=panel_bg,
        header_bg=header_bg,
        window_bg=window_bg,
        view_bg=view_bg,
        sidebar_bg=sidebar_bg,
        card_bg=card_bg,
        dialog_bg=dialog_bg,
        border=border,
        folder_body=folder_body,
        folder_tab=folder_tab,
        folder_symbol=folder_symbol,
        red=red,
        yellow=yellow,
        orange=orange,
        green=green,
        cyan=cyan,
        blue=blue,
        magenta=magenta,
        brown=brown,
        bright_red=bright_red,
        bright_yellow=bright_yellow,
        bright_green=bright_green,
        bright_cyan=bright_cyan,
        bright_blue=bright_blue,
        bright_magenta=bright_magenta,
        extracted_swatches=[accent, secondary, tertiary, background, foreground],
        fg_bg_contrast=round(contrast_ratio(foreground, background), 2),
        on_accent_contrast=round(contrast_ratio(on_accent, accent), 2),
        **colors,
    )


def build_palette_from_colors(
    accent: str,
    background_seed: str,
    mode: str = "dark",
    extract_mode: str = "auto",
    wallpaper: str = "",
    surface_tint: float = 0.45,
    saturation: float = 1.0,
    hue_shift: float = 0.0,
    clusters: Optional[List[Tuple[OKLab, float]]] = None,
    extracted_swatches: Optional[List[str]] = None,
    overrides: Optional[Dict[str, object]] = None,
    apply_hue_shift: bool = True,
    ansi_chroma_ref: Optional[float] = None,
) -> Palette:
    """Construct a complete, WCAG-verified Palette from accent and surface seed colors."""
    is_dark = mode != "light"
    tint = max(0.0, min(1.0, float(surface_tint)))
    sat = max(0.2, min(1.8, float(saturation)))
    hs = max(-180.0, min(180.0, float(hue_shift)))
    clusters = clusters or []

    if apply_hue_shift and abs(hs) > 1e-6:
        accent = shift_hue(accent, hs)
        background_seed = shift_hue(background_seed, hs)
        if clusters:
            clusters = [(_rotate_oklab_hue(lab, hs), w) for lab, w in clusters]

    L_seed, C_seed, H_bg = rgb_to_oklch(hex_to_rgb(background_seed))
    _, C_acc, H_acc = rgb_to_oklch(hex_to_rgb(accent))

    # If background seed is essentially gray, inherit subtle hue from accent only when accent is chromatic.
    # In explicit `monochrome` mode, unify surface hue with the accent hue and keep chroma understated
    # so two-tone wallpapers (e.g. blue sky + orange sun) become true single-hue monochrome.
    is_achromatic_theme = C_seed < 0.015 and C_acc < 0.025
    if extract_mode == "monochrome":
        surface_hue = H_acc if C_acc >= 0.010 else (H_bg if C_seed >= 0.015 else 250.0)
    else:
        surface_hue = H_bg if C_seed >= 0.015 else (H_acc if C_acc >= 0.025 else 250.0)

    # Adapt surface chroma to BOTH user tint slider and the wallpaper's actual backdrop richness,
    # while keeping genuine monochrome wallpapers clean neutral graphite/alabaster.
    if is_achromatic_theme:
        surface_chroma = min(0.004, max(C_seed, C_acc * 0.35) * max(0.2, tint))
    else:
        ambient_chroma_boost = min(0.022, C_seed * 0.26)
        surface_chroma = min(
            0.054,
            (0.004 + (0.028 + ambient_chroma_boost) * tint) * max(0.3, min(1.3, sat)),
        )
        if extract_mode == "monochrome":
            surface_chroma = min(0.014, surface_chroma)

    if is_dark:
        # Omarchy-calibrated adaptive dark surface band (L ≈ 0.198–0.285):
        # pitch-dark wallpapers stay sleek obsidian/graphite (~0.20), midnight themes sit at
        # Tokyo Night / Catppuccin (~0.23–0.24), and airy/misty photos (Everforest, Nord, Ristretto)
        # breathe at ~0.26–0.285 instead of being crushed to black.
        bg_L = max(0.198, min(0.285, 0.196 + max(0.0, min(0.55, L_seed - 0.13)) * 0.24))
        background = rgb_to_hex(oklch_to_rgb((bg_L, surface_chroma, surface_hue)))
        dark_background = rgb_to_hex(oklch_to_rgb((bg_L - 0.022, surface_chroma * 0.92, surface_hue)))
        darker_background = rgb_to_hex(oklch_to_rgb((bg_L - 0.040, surface_chroma * 0.85, surface_hue)))
        lighter_background = rgb_to_hex(oklch_to_rgb((bg_L + 0.054, surface_chroma * 1.08, surface_hue)))

        panel_bg = rgb_to_hex(oklch_to_rgb((bg_L - 0.022, surface_chroma * 0.95, surface_hue)))
        header_bg = rgb_to_hex(oklch_to_rgb((bg_L + 0.018, surface_chroma * 1.02, surface_hue)))
        window_bg = background
        view_bg = rgb_to_hex(oklch_to_rgb((bg_L + 0.006, surface_chroma * 0.96, surface_hue)))
        sidebar_bg = rgb_to_hex(oklch_to_rgb((bg_L - 0.020, surface_chroma * 0.96, surface_hue)))
        card_bg = rgb_to_hex(oklch_to_rgb((bg_L + 0.042, surface_chroma * 1.06, surface_hue)))
        dialog_bg = rgb_to_hex(oklch_to_rgb((bg_L + 0.062, surface_chroma * 1.08, surface_hue)))
        border = rgb_to_hex(oklch_to_rgb((bg_L + 0.105, surface_chroma * 1.02, surface_hue)))

        # Atmospheric softly-tinted foreground (inspired by Catppuccin #cdd6f4, Everforest #d3c6aa,
        # Nord #d8dee9) rather than harsh clinical pure white, while preserving WCAG AAA (>= 9:1).
        fg_chroma = 0.002 if is_achromatic_theme else min(0.032, max(0.014, surface_chroma * 0.92))
        fg_seed = rgb_to_hex(oklch_to_rgb((0.892, fg_chroma, surface_hue)))
        foreground = ensure_contrast(fg_seed, background, min_ratio=8.5, prefer_lighter=True)
        dark_foreground = ensure_contrast(
            rgb_to_hex(oklch_to_rgb((0.725, min(0.030, fg_chroma * 0.95), surface_hue))),
            background,
            min_ratio=4.8,
            prefer_lighter=True,
        )
        light_foreground = ensure_contrast(adjust_lightness(foreground, 0.035), background, min_ratio=9.5, prefer_lighter=True)
        bright_foreground = ensure_contrast(
            rgb_to_hex(oklch_to_rgb((0.965, min(0.014, fg_chroma * 0.45), surface_hue))),
            background,
            min_ratio=10.5,
            prefer_lighter=True,
        )
    else:
        bg_L = max(0.946, min(0.968, 0.964 - min(0.015, C_seed * 0.12)))
        light_chroma = min(0.028, surface_chroma * 0.62)
        background = rgb_to_hex(oklch_to_rgb((bg_L, light_chroma, surface_hue)))
        dark_background = rgb_to_hex(oklch_to_rgb((bg_L - 0.042, light_chroma * 1.18, surface_hue)))
        darker_background = rgb_to_hex(oklch_to_rgb((bg_L - 0.080, light_chroma * 1.25, surface_hue)))
        lighter_background = rgb_to_hex(oklch_to_rgb((min(0.990, bg_L + 0.026), light_chroma * 0.65, surface_hue)))

        panel_bg = rgb_to_hex(oklch_to_rgb((bg_L - 0.028, light_chroma * 1.15, surface_hue)))
        header_bg = rgb_to_hex(oklch_to_rgb((bg_L - 0.020, light_chroma * 1.10, surface_hue)))
        window_bg = background
        view_bg = lighter_background
        sidebar_bg = rgb_to_hex(oklch_to_rgb((bg_L - 0.024, light_chroma * 1.12, surface_hue)))
        card_bg = rgb_to_hex(oklch_to_rgb((min(0.986, bg_L + 0.020), light_chroma * 0.72, surface_hue)))
        dialog_bg = lighter_background
        border = rgb_to_hex(oklch_to_rgb((bg_L - 0.130, light_chroma * 1.25, surface_hue)))

        # Softly tinted deep slate/plum/ink foreground (like Catppuccin Latte #4c4f69 & Rose Pine
        # Dawn #575279) instead of harsh pitch-black, while maintaining WCAG AAA (>= 8.5:1).
        fg_chroma = 0.002 if is_achromatic_theme else min(0.038, max(0.016, surface_chroma * 1.05))
        fg_hue = surface_hue if C_seed >= 0.015 else H_acc
        fg_seed = rgb_to_hex(oklch_to_rgb((0.315, fg_chroma, fg_hue)))
        foreground = ensure_contrast(fg_seed, background, min_ratio=8.5, prefer_lighter=False)
        dark_foreground = ensure_contrast(
            rgb_to_hex(oklch_to_rgb((0.465, min(0.034, fg_chroma * 0.90), fg_hue))),
            background,
            min_ratio=4.8,
            prefer_lighter=False,
        )
        light_foreground = ensure_contrast(adjust_lightness(foreground, -0.04), background, min_ratio=9.5, prefer_lighter=False)
        bright_foreground = ensure_contrast(
            rgb_to_hex(oklch_to_rgb((0.180, min(0.018, fg_chroma * 0.50), fg_hue))),
            background,
            min_ratio=10.5,
            prefer_lighter=False,
        )

    # Ensure accent stands out clearly against background (at least 3.2:1 UI contrast)
    accent = ensure_contrast(accent, background, min_ratio=3.4, prefer_lighter=is_dark)
    if not is_dark:
        aL, aC, aH = rgb_to_oklch(hex_to_rgb(accent))
        warmed_h = _warm_dark_yellow_hue(aL, aC, aH)
        if abs(warmed_h - aH) > 0.5:
            accent = ensure_contrast(
                rgb_to_hex(oklch_to_rgb((aL, aC, warmed_h))),
                background,
                min_ratio=3.4,
                prefer_lighter=False,
            )
    primary, secondary, tertiary = _pick_harmonious_accents(accent, clusters, extract_mode, sat, is_dark)
    secondary = ensure_contrast(secondary, background, min_ratio=3.2, prefer_lighter=is_dark)
    tertiary = ensure_contrast(tertiary, background, min_ratio=3.2, prefer_lighter=is_dark)

    on_accent = pick_on_color(primary, min_ratio=4.5)
    accent_hover = _bounded_lightness_shift(primary, on_accent, 0.06 if is_dark else -0.06, min_ratio=4.5)
    accent_active = _bounded_lightness_shift(primary, on_accent, -0.06 if is_dark else -0.11, min_ratio=4.5)

    selection = mix_oklab(background, primary, 0.28 if is_dark else 0.22)
    selection_background = primary
    selection_foreground = on_accent
    cursor = primary
    muted = mix_oklab(background, foreground, 0.45)
    # Keep muted labels/comments WCAG AA readable on both the main background and card surfaces.
    muted = ensure_contrast(muted, background, min_ratio=4.5, prefer_lighter=is_dark)
    muted = ensure_contrast(muted, card_bg, min_ratio=4.5, prefer_lighter=is_dark)
    muted = ensure_contrast(muted, background, min_ratio=4.5, prefer_lighter=is_dark)

    # Mint folder colors harmonized with accent (preserving neutral silver on monochrome themes)
    L_acc, C_a, H_a = rgb_to_oklch(hex_to_rgb(primary))
    folder_c = C_a * 0.90 if C_a < 0.05 else min(0.20, max(0.06, C_a * 0.92))
    folder_body = rgb_to_hex(oklch_to_rgb((max(0.50, min(0.72, L_acc)), folder_c, H_a)))
    folder_tab = adjust_lightness(folder_body, -0.11)
    folder_symbol = adjust_lightness(folder_body, -0.24)

    ansi = _build_ansi_palette(
        accent=primary,
        clusters=clusters,
        background=background,
        foreground=foreground,
        dark_bg=dark_background,
        lighter_bg=lighter_background,
        dark_fg=dark_foreground,
        light_fg=light_foreground,
        bright_fg=bright_foreground,
        is_dark=is_dark,
        saturation=sat,
        extract_mode=extract_mode,
        ansi_chroma_ref=ansi_chroma_ref,
    )

    data: Dict[str, object] = {
        "mode": "dark" if is_dark else "light",
        "extract_mode": extract_mode,
        "wallpaper": wallpaper,
        "surface_tint": round(tint, 3),
        "saturation": round(sat, 3),
        "hue_shift": round(hs, 3),
        "accent": primary,
        "secondary": secondary,
        "tertiary": tertiary,
        "accent_hover": accent_hover,
        "accent_active": accent_active,
        "on_accent": on_accent,
        "selection": selection,
        "selection_background": selection_background,
        "selection_foreground": selection_foreground,
        "cursor": cursor,
        "muted": muted,
        "background": background,
        "dark_background": dark_background,
        "darker_background": darker_background,
        "lighter_background": lighter_background,
        "foreground": foreground,
        "dark_foreground": dark_foreground,
        "light_foreground": light_foreground,
        "bright_foreground": bright_foreground,
        "panel_bg": panel_bg,
        "header_bg": header_bg,
        "window_bg": window_bg,
        "view_bg": view_bg,
        "sidebar_bg": sidebar_bg,
        "card_bg": card_bg,
        "dialog_bg": dialog_bg,
        "border": border,
        "folder_body": folder_body,
        "folder_tab": folder_tab,
        "folder_symbol": folder_symbol,
        **ansi,
    }

    if overrides:
        for key, val in overrides.items():
            if key in data and isinstance(val, str) and val.startswith("#"):
                data[key] = val.lower()

    data["extracted_swatches"] = extracted_swatches or [primary, secondary, tertiary, background, foreground]
    data["fg_bg_contrast"] = round(contrast_ratio(str(data["foreground"]), str(data["background"])), 2)
    data["on_accent_contrast"] = round(contrast_ratio(str(data["on_accent"]), str(data["accent"])), 2)

    return Palette(**data)  # type: ignore[arg-type]


def extract_palette(
    image_path: str | Path,
    mode: str = "auto",
    extract_mode: str = "auto",
    surface_tint: float = 0.45,
    saturation: float = 1.0,
    hue_shift: float = 0.0,
    accent_override: Optional[str] = None,
) -> Palette:
    """Extract a complete, contrast-guaranteed Palette from a wallpaper image."""
    if extract_mode not in EXTRACT_MODES:
        raise ValueError(f"Unknown extract_mode {extract_mode!r}; expected one of {EXTRACT_MODES}")
    if mode not in ("auto", "dark", "light"):
        raise ValueError(f"Unknown mode {mode!r}; expected 'auto', 'dark', or 'light'")

    hs = max(-180.0, min(180.0, float(hue_shift)))
    abs_wallpaper = str(Path(image_path).expanduser().resolve())
    mean_L, raw_clusters = _extract_clusters_cached(abs_wallpaper)

    resolved_mode = mode
    if resolved_mode == "auto":
        resolved_mode = "light" if mean_L >= 0.62 else "dark"
    is_dark = resolved_mode == "dark"

    clusters: List[Tuple[OKLab, float]] = [(lab, w) for lab, w, _area in raw_clusters]
    swatches = [rgb_to_hex(oklab_to_rgb(lab)) for lab, _ in clusters[:8]]

    # Choose atmospheric backdrop seed by area & calmness (not neon highlights)
    bg_seed = _select_ambient_backdrop(raw_clusters, is_dark=is_dark)
    bg_lch = rgb_to_oklch(hex_to_rgb(bg_seed))

    max_cluster_chroma = max(
        (math.hypot(a, b) for (_L, a, b), _w, _area in raw_clusters),
        default=0.0,
    )
    achromatic_source = max_cluster_chroma < 0.012

    best_lab = max(
        raw_clusters,
        key=lambda item: _score_accent_cluster(item[0], item[1], extract_mode, bg_lch=bg_lch),
    )[0]
    raw_accent = rgb_to_hex(oklab_to_rgb(best_lab))
    extracted_accent_hex = _apply_extract_style(
        raw_accent,
        extract_mode,
        saturation,
        is_dark,
        achromatic_source=achromatic_source,
    )
    _, extracted_chroma, _ = rgb_to_oklch(hex_to_rgb(extracted_accent_hex))

    if accent_override:
        accent_hex = rgb_to_hex(hex_to_rgb(accent_override))
        if abs(hs) > 1e-6:
            bg_seed = shift_hue(bg_seed, hs)
            clusters = [(_rotate_oklab_hue(lab, hs), w) for lab, w in clusters]
        apply_hue_shift = False
    else:
        accent_hex = extracted_accent_hex
        apply_hue_shift = True

    return build_palette_from_colors(
        accent=accent_hex,
        background_seed=bg_seed,
        mode=resolved_mode,
        extract_mode=extract_mode,
        wallpaper=abs_wallpaper,
        surface_tint=surface_tint,
        saturation=saturation,
        hue_shift=hs,
        clusters=clusters,
        extracted_swatches=swatches,
        apply_hue_shift=apply_hue_shift,
        ansi_chroma_ref=extracted_chroma,
    )
