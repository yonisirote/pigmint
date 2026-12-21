"""Pure-Python perceptual OKLab/OKLCH color math and WCAG 2.1 contrast utilities."""

from __future__ import annotations

import math
import re
from typing import Tuple

RGB = Tuple[int, int, int]
OKLab = Tuple[float, float, float]
OKLCH = Tuple[float, float, float]

_HEX_RE = re.compile(r"^#?([0-9a-fA-F]{6}|[0-9a-fA-F]{3}|[0-9a-fA-F]{8})$")
_RGB_RE = re.compile(
    r"^rgba?\(\s*([0-9]+(?:\.[0-9]+)?)\s*,\s*([0-9]+(?:\.[0-9]+)?)\s*,\s*([0-9]+(?:\.[0-9]+)?)"
    r"(?:\s*,\s*([0-9]+(?:\.[0-9]+)?))?\s*\)$",
    re.IGNORECASE,
)


def clamp_srgb(rgb: Tuple[float, float, float]) -> RGB:
    """Clamp floating RGB components into [0, 255] integers."""
    return (
        max(0, min(255, int(round(rgb[0])))),
        max(0, min(255, int(round(rgb[1])))),
        max(0, min(255, int(round(rgb[2])))),
    )


def hex_to_rgb(value: str) -> RGB:
    """Parse #RRGGBB, #RGB, or #RRGGBBAA into an (r, g, b) tuple."""
    match = _HEX_RE.match(value.strip())
    if not match:
        raise ValueError(f"Invalid hex color: {value!r}")
    digits = match.group(1)
    if len(digits) == 3:
        digits = "".join(ch * 2 for ch in digits)
    return (int(digits[0:2], 16), int(digits[2:4], 16), int(digits[4:6], 16))


def rgb_to_hex(rgb: RGB) -> str:
    """Format an (r, g, b) tuple as lowercase #rrggbb."""
    r, g, b = clamp_srgb(rgb)
    return f"#{r:02x}{g:02x}{b:02x}"


def parse_color(value: str) -> Tuple[RGB, float]:
    """Parse hex or rgb()/rgba() string into ((r, g, b), alpha)."""
    s = value.strip()
    if s.startswith("#") or _HEX_RE.match(s):
        match = _HEX_RE.match(s)
        if not match:
            raise ValueError(f"Invalid color: {value!r}")
        digits = match.group(1)
        if len(digits) == 3:
            digits = "".join(ch * 2 for ch in digits)
            alpha = 1.0
        elif len(digits) == 8:
            alpha = int(digits[6:8], 16) / 255.0
        else:
            alpha = 1.0
        return (int(digits[0:2], 16), int(digits[2:4], 16), int(digits[4:6], 16)), alpha

    match = _RGB_RE.match(s)
    if match:
        r = max(0, min(255, int(round(float(match.group(1))))))
        g = max(0, min(255, int(round(float(match.group(2))))))
        b = max(0, min(255, int(round(float(match.group(3))))))
        alpha = 1.0 if match.group(4) is None else max(0.0, min(1.0, float(match.group(4))))
        return (r, g, b), alpha

    raise ValueError(f"Unsupported color syntax: {value!r}")


def format_rgb_csv(rgb: RGB) -> str:
    """Format (r, g, b) as 'r, g, b'."""
    r, g, b = clamp_srgb(rgb)
    return f"{r}, {g}, {b}"


def rgb_to_argb_signed32(rgb: RGB, alpha: int = 255) -> int:
    """Convert RGB to Chromium's signed 32-bit ARGB integer."""
    r, g, b = clamp_srgb(rgb)
    u32 = ((alpha & 0xFF) << 24) | (r << 16) | (g << 8) | b
    return u32 - 0x100000000 if u32 >= 0x80000000 else u32


def _srgb_to_linear(channel: float) -> float:
    c = channel / 255.0
    if c <= 0.04045:
        return c / 12.92
    return ((c + 0.055) / 1.055) ** 2.4


def _linear_to_srgb_float(channel: float) -> float:
    if channel <= 0.0031308:
        v = 12.92 * channel
    else:
        v = 1.055 * (channel ** (1.0 / 2.4)) - 0.055
    return v * 255.0


def rgb_to_oklab(rgb: RGB) -> OKLab:
    """Convert sRGB (0-255) to perceptual OKLab (L in [0,1], a, b)."""
    r = _srgb_to_linear(rgb[0])
    g = _srgb_to_linear(rgb[1])
    b = _srgb_to_linear(rgb[2])

    l_ = 0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b
    m_ = 0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b
    s_ = 0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b

    l_c = math.copysign(abs(l_) ** (1.0 / 3.0), l_)
    m_c = math.copysign(abs(m_) ** (1.0 / 3.0), m_)
    s_c = math.copysign(abs(s_) ** (1.0 / 3.0), s_)

    L = 0.2104542553 * l_c + 0.7936177850 * m_c - 0.0040720468 * s_c
    a = 1.9779984951 * l_c - 2.4285922050 * m_c + 0.4505937099 * s_c
    b_lab = 0.0259040371 * l_c + 0.7827717662 * m_c - 0.8086757660 * s_c
    return (L, a, b_lab)


def _oklab_to_linear_rgb(lab: OKLab) -> Tuple[float, float, float]:
    L, a, b_lab = lab
    l_c = L + 0.3963377774 * a + 0.2158037573 * b_lab
    m_c = L - 0.1055613458 * a - 0.0638541728 * b_lab
    s_c = L - 0.0894841775 * a - 1.2914855480 * b_lab

    l_ = l_c * l_c * l_c
    m_ = m_c * m_c * m_c
    s_ = s_c * s_c * s_c

    r = +4.0767416621 * l_ - 3.3077115913 * m_ + 0.2309699292 * s_
    g = -1.2684380046 * l_ + 2.6097574011 * m_ - 0.3413193965 * s_
    b = -0.0041960863 * l_ - 0.7034186147 * m_ + 1.7076147010 * s_
    return (r, g, b)


def _in_srgb_gamut(lin: Tuple[float, float, float], eps: float = 1e-4) -> bool:
    return all(-eps <= c <= 1.0 + eps for c in lin)


def oklab_to_rgb(lab: OKLab) -> RGB:
    """Convert OKLab to sRGB with hue-preserving chroma gamut mapping."""
    L, a, b_lab = lab
    if L <= 0.0:
        return (0, 0, 0)
    if L >= 1.0:
        return (255, 255, 255)

    lin = _oklab_to_linear_rgb((L, a, b_lab))
    if not _in_srgb_gamut(lin):
        # Binary search scaling factor on chroma (a, b) to stay inside sRGB gamut without shifting hue
        lo, hi = 0.0, 1.0
        for _ in range(18):
            mid = 0.5 * (lo + hi)
            test_lin = _oklab_to_linear_rgb((L, a * mid, b_lab * mid))
            if _in_srgb_gamut(test_lin):
                lo = mid
            else:
                hi = mid
        lin = _oklab_to_linear_rgb((L, a * lo, b_lab * lo))

    return clamp_srgb(
        (
            _linear_to_srgb_float(max(0.0, min(1.0, lin[0]))),
            _linear_to_srgb_float(max(0.0, min(1.0, lin[1]))),
            _linear_to_srgb_float(max(0.0, min(1.0, lin[2]))),
        )
    )


def rgb_to_oklch(rgb: RGB) -> OKLCH:
    """Convert sRGB (0-255) to OKLCH (L in [0,1], C >= 0, H in [0, 360))."""
    L, a, b_lab = rgb_to_oklab(rgb)
    C = math.hypot(a, b_lab)
    H = (math.degrees(math.atan2(b_lab, a)) + 360.0) % 360.0 if C > 1e-6 else 0.0
    return (L, C, H)


def oklch_to_rgb(lch: OKLCH) -> RGB:
    """Convert OKLCH (L, C, H degrees) to gamut-mapped sRGB."""
    L, C, H = lch
    C = max(0.0, C)
    rad = math.radians(H % 360.0)
    return oklab_to_rgb((L, C * math.cos(rad), C * math.sin(rad)))


def relative_luminance(rgb: RGB) -> float:
    """Compute WCAG 2.1 relative luminance in [0.0, 1.0]."""
    r = _srgb_to_linear(rgb[0])
    g = _srgb_to_linear(rgb[1])
    b = _srgb_to_linear(rgb[2])
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast_ratio(c1: RGB | str, c2: RGB | str) -> float:
    """Compute WCAG 2.1 contrast ratio (>= 1.0) between two colors."""
    rgb1 = hex_to_rgb(c1) if isinstance(c1, str) else c1
    rgb2 = hex_to_rgb(c2) if isinstance(c2, str) else c2
    l1 = relative_luminance(rgb1)
    l2 = relative_luminance(rgb2)
    lighter, darker = max(l1, l2), min(l1, l2)
    return (lighter + 0.05) / (darker + 0.05)


def mix_oklab(c1: str | RGB, c2: str | RGB, ratio: float) -> str:
    """Interpolate perceptually in OKLab between c1 (ratio=0) and c2 (ratio=1)."""
    rgb1 = hex_to_rgb(c1) if isinstance(c1, str) else c1
    rgb2 = hex_to_rgb(c2) if isinstance(c2, str) else c2
    t = max(0.0, min(1.0, float(ratio)))
    L1, a1, b1 = rgb_to_oklab(rgb1)
    L2, a2, b2 = rgb_to_oklab(rgb2)
    return rgb_to_hex(
        oklab_to_rgb((L1 + (L2 - L1) * t, a1 + (a2 - a1) * t, b1 + (b2 - b1) * t))
    )


def adjust_lightness(color: str | RGB, delta: float) -> str:
    """Shift OKLCH lightness L by delta while preserving hue and chroma (gamut-mapped)."""
    rgb = hex_to_rgb(color) if isinstance(color, str) else color
    L, C, H = rgb_to_oklch(rgb)
    return rgb_to_hex(oklch_to_rgb((max(0.0, min(1.0, L + delta)), C, H)))


def adjust_chroma(color: str | RGB, factor: float) -> str:
    """Scale OKLCH chroma by factor."""
    rgb = hex_to_rgb(color) if isinstance(color, str) else color
    L, C, H = rgb_to_oklch(rgb)
    return rgb_to_hex(oklch_to_rgb((L, max(0.0, C * factor), H)))


def shift_hue(color: str | RGB, degrees: float) -> str:
    """Rotate OKLCH hue by degrees."""
    rgb = hex_to_rgb(color) if isinstance(color, str) else color
    L, C, H = rgb_to_oklch(rgb)
    return rgb_to_hex(oklch_to_rgb((L, C, (H + degrees) % 360.0)))


def ensure_contrast(
    fg: str | RGB,
    bg: str | RGB,
    min_ratio: float = 4.5,
    prefer_lighter: bool | None = None,
) -> str:
    """Adjust foreground OKLCH lightness until WCAG contrast against bg >= min_ratio."""
    fg_rgb = hex_to_rgb(fg) if isinstance(fg, str) else fg
    bg_rgb = hex_to_rgb(bg) if isinstance(bg, str) else bg

    if contrast_ratio(fg_rgb, bg_rgb) >= min_ratio:
        return rgb_to_hex(fg_rgb)

    L_fg, C_fg, H_fg = rgb_to_oklch(fg_rgb)
    bg_lum = relative_luminance(bg_rgb)
    if prefer_lighter is None:
        # Pick direction with higher maximum achievable contrast
        white_cr = contrast_ratio((255, 255, 255), bg_rgb)
        black_cr = contrast_ratio((0, 0, 0), bg_rgb)
        go_lighter = white_cr >= black_cr if bg_lum < 0.18 else False
        if white_cr >= min_ratio and bg_lum < 0.35:
            go_lighter = True
        elif black_cr >= min_ratio and bg_lum >= 0.35:
            go_lighter = False
    else:
        go_lighter = prefer_lighter

    def try_direction(lighter: bool) -> Tuple[str, float]:
        lo, hi = (L_fg, 1.0) if lighter else (0.0, L_fg)
        best_rgb = (255, 255, 255) if lighter else (0, 0, 0)
        best_cr = contrast_ratio(best_rgb, bg_rgb)
        if best_cr < min_ratio:
            return rgb_to_hex(best_rgb), best_cr
        for _ in range(22):
            mid = 0.5 * (lo + hi)
            cand = oklch_to_rgb((mid, C_fg, H_fg))
            cr = contrast_ratio(cand, bg_rgb)
            if cr >= min_ratio:
                best_rgb = cand
                best_cr = cr
                if lighter:
                    hi = mid
                else:
                    lo = mid
            else:
                if lighter:
                    lo = mid
                else:
                    hi = mid
        return rgb_to_hex(best_rgb), best_cr

    hex_primary, cr_primary = try_direction(go_lighter)
    if cr_primary >= min_ratio:
        return hex_primary
    hex_alt, cr_alt = try_direction(not go_lighter)
    return hex_primary if cr_primary >= cr_alt else hex_alt


def pick_on_color(bg: str | RGB, min_ratio: float = 4.5) -> str:
    """Pick a high-contrast dark or light foreground color suitable for text on bg."""
    bg_rgb = hex_to_rgb(bg) if isinstance(bg, str) else bg
    light_opt = (248, 250, 252)
    dark_opt = (18, 20, 24)
    if contrast_ratio(light_opt, bg_rgb) >= contrast_ratio(dark_opt, bg_rgb):
        return ensure_contrast(light_opt, bg_rgb, min_ratio=min_ratio, prefer_lighter=True)
    return ensure_contrast(dark_opt, bg_rgb, min_ratio=min_ratio, prefer_lighter=False)
