"""Tests for OKLab/OKLCH conversions, perceptual transforms, and WCAG contrast math."""

from pigmint.oklab import (
    adjust_lightness,
    contrast_ratio,
    ensure_contrast,
    hex_to_rgb,
    mix_oklab,
    oklab_to_rgb,
    oklch_to_rgb,
    parse_color,
    pick_on_color,
    relative_luminance,
    rgb_to_argb_signed32,
    rgb_to_hex,
    rgb_to_oklab,
    rgb_to_oklch,
    shift_hue,
)


def test_oklab_round_trip_precision() -> None:
    samples = [
        (0, 0, 0),
        (255, 255, 255),
        (53, 168, 84),
        (255, 110, 64),
        (34, 211, 188),
        (120, 125, 130),
    ]
    for rgb in samples:
        lab = rgb_to_oklab(rgb)
        back = oklab_to_rgb(lab)
        for c1, c2 in zip(rgb, back):
            assert abs(c1 - c2) <= 1

        lch = rgb_to_oklch(rgb)
        back2 = oklch_to_rgb(lch)
        for c1, c2 in zip(rgb, back2):
            assert abs(c1 - c2) <= 1


def test_gamut_mapping_preserves_valid_srgb() -> None:
    # Extreme high-chroma OKLCH must project cleanly into [0..255]
    rgb = oklch_to_rgb((0.7, 0.45, 145.0))
    assert all(0 <= ch <= 255 for ch in rgb)


def test_parse_color_formats() -> None:
    assert parse_color("#35a854") == ((53, 168, 84), 1.0)
    assert parse_color("#abc") == ((0xAA, 0xBB, 0xCC), 1.0)
    rgb, alpha = parse_color("rgba(10, 20, 30, 0.5)")
    assert rgb == (10, 20, 30)
    assert abs(alpha - 0.5) < 1e-6


def test_wcag_contrast_and_ensure_contrast() -> None:
    assert relative_luminance((0, 0, 0)) == 0.0
    assert abs(relative_luminance((255, 255, 255)) - 1.0) < 1e-6
    assert abs(contrast_ratio("#ffffff", "#000000") - 21.0) < 0.01

    adjusted_dark = ensure_contrast("#3b4252", "#11131a", min_ratio=7.0, prefer_lighter=True)
    assert contrast_ratio(adjusted_dark, "#11131a") >= 7.0

    adjusted_light = ensure_contrast("#a0aec0", "#f7fafc", min_ratio=7.0, prefer_lighter=False)
    assert contrast_ratio(adjusted_light, "#f7fafc") >= 7.0

    assert contrast_ratio(pick_on_color("#ff6e40"), "#ff6e40") >= 4.5
    assert contrast_ratio(pick_on_color("#1e293b"), "#1e293b") >= 4.5


def test_perceptual_helpers_and_argb32() -> None:
    mid = mix_oklab("#000000", "#ffffff", 0.5)
    r, g, b = hex_to_rgb(mid)
    assert 95 <= r <= 165 and r == g == b

    lighter = adjust_lightness("#35a854", 0.12)
    assert rgb_to_oklch(hex_to_rgb(lighter))[0] > rgb_to_oklch(hex_to_rgb("#35a854"))[0]

    shifted = shift_hue("#ff0000", 120.0)
    assert shifted != "#ff0000"

    assert rgb_to_hex((255, 0, 128)) == "#ff0080"
    assert rgb_to_argb_signed32((255, 110, 64)) == -37312  # 0xFFFF6E40 signed 32-bit
