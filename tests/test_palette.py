"""Tests for OKLab palette extraction, modes, contrast enforcement, and serialization."""

from pathlib import Path

from pigmint.oklab import contrast_ratio
from pigmint.palette import EXTRACT_MODES, Palette, extract_palette


def test_auto_dark_light_detection_and_wcag(sample_wallpapers: dict[str, Path]) -> None:
    pal_sunset = extract_palette(sample_wallpapers["sunset_cyber"])
    assert pal_sunset.mode == "dark"
    assert contrast_ratio(pal_sunset.foreground, pal_sunset.background) >= 7.0
    assert contrast_ratio(pal_sunset.dark_foreground, pal_sunset.background) >= 4.5
    assert contrast_ratio(pal_sunset.on_accent, pal_sunset.accent) >= 4.5

    pal_ocean = extract_palette(sample_wallpapers["ocean_forest"])
    assert pal_ocean.mode == "dark"

    pal_snow = extract_palette(sample_wallpapers["nordic_snow"])
    assert pal_snow.mode == "light"
    assert contrast_ratio(pal_snow.foreground, pal_snow.background) >= 7.0
    assert contrast_ratio(pal_snow.on_accent, pal_snow.accent) >= 4.5

    # All chromatic ANSI terminal colors must remain readable against terminal background
    for idx in (1, 2, 3, 4, 5, 6, 9, 10, 11, 12, 13, 14):
        col = getattr(pal_sunset, f"color{idx}")
        assert contrast_ratio(col, pal_sunset.background) >= 4.45


def test_all_extraction_modes_and_overrides(sample_wallpapers: dict[str, Path]) -> None:
    wp = sample_wallpapers["sunset_cyber"]
    accents = set()
    for mode in EXTRACT_MODES:
        pal = extract_palette(wp, extract_mode=mode)
        assert pal.extract_mode == mode
        assert pal.accent.startswith("#") and len(pal.accent) == 7
        accents.add(pal.accent)
    assert len(accents) >= 3

    forced = extract_palette(wp, mode="light", accent_override="#8c5dd9", surface_tint=0.8)
    assert forced.mode == "light"
    assert forced.surface_tint == 0.8


def test_colors_toml_and_json_roundtrip(sample_wallpapers: dict[str, Path]) -> None:
    pal = extract_palette(sample_wallpapers["ocean_forest"], extract_mode="vibrant")
    toml_text = pal.to_colors_toml()
    restored = Palette.from_colors_toml(toml_text)
    assert restored.mode == pal.mode
    assert restored.accent == pal.accent
    assert restored.background == pal.background
    assert restored.color4 == pal.color4
    assert '"accent"' in pal.to_json()
