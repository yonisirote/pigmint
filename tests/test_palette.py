"""Tests for OKLab palette extraction, modes, contrast enforcement, and serialization."""

from pathlib import Path

from PIL import Image

from pigmint.config import PigmintConfig
from pigmint.oklab import contrast_ratio, hex_to_rgb, rgb_to_oklch
from pigmint.palette import EXTRACT_MODES, Palette, _sample_image, build_palette_from_colors, extract_palette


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


def test_transparent_rgba_pixels_are_ignored(tmp_path: Path) -> None:
    img = Image.new("RGBA", (160, 80), (255, 0, 255, 0))  # transparent vivid magenta must be ignored
    for x in range(80, 160):
        for y in range(80):
            img.putpixel((x, y), (230, 120, 40, 255))
    wp = tmp_path / "transparent_alpha.png"
    img.save(wp)

    samples, _mean_l = _sample_image(wp)
    assert samples
    assert all(not (s.rgb[0] > 220 and s.rgb[2] > 180) for s in samples)
    assert all(s.rgb[0] >= 200 and s.rgb[2] <= 90 for s in samples)


def test_light_mode_ansi_white_and_muted_contrast(sample_wallpapers: dict[str, Path]) -> None:
    pal = extract_palette(sample_wallpapers["nordic_snow"])
    assert pal.mode == "light"

    assert contrast_ratio(pal.color7, pal.background) >= 4.5
    assert contrast_ratio(pal.color15, pal.background) >= 4.5
    assert pal.color7 == pal.dark_foreground
    assert pal.color15 == pal.foreground

    assert contrast_ratio(pal.muted, pal.background) >= 4.5
    assert contrast_ratio(pal.muted, pal.card_bg) >= 4.5

    for wp_name in ("sunset_cyber", "ocean_forest", "nordic_snow"):
        p = extract_palette(sample_wallpapers[wp_name])
        assert contrast_ratio(p.muted, p.background) >= 4.5
        assert contrast_ratio(p.muted, p.card_bg) >= 4.5
        assert contrast_ratio(p.on_accent, p.accent_hover) >= 4.5
        assert contrast_ratio(p.on_accent, p.accent_active) >= 4.5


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


def test_colors_toml_escapes_special_wallpaper_path(tmp_path: Path) -> None:
    wp = tmp_path / 'wall "quoted" \\backslash.png'
    Image.new("RGB", (32, 32), (40, 90, 180)).save(wp)

    pal = extract_palette(
        wp,
        mode="dark",
        extract_mode="vibrant",
        surface_tint=0.73,
        saturation=1.42,
    )
    assert '"' in pal.wallpaper and "\\" in pal.wallpaper
    toml_text = pal.to_colors_toml()
    restored = Palette.from_colors_toml(toml_text)
    assert restored.wallpaper == pal.wallpaper
    assert restored.surface_tint == pal.surface_tint
    assert restored.saturation == pal.saturation


def test_hue_shift_rotates_accent_and_preserves_wcag(sample_wallpapers: dict[str, Path]) -> None:
    wp = sample_wallpapers["sunset_cyber"]
    base = extract_palette(wp, mode="dark", extract_mode="vibrant", hue_shift=0.0)
    shifted = extract_palette(wp, mode="dark", extract_mode="vibrant", hue_shift=90.0)

    _, _, h_base = rgb_to_oklch(hex_to_rgb(base.accent))
    _, _, h_shift = rgb_to_oklch(hex_to_rgb(shifted.accent))
    diff = (h_shift - h_base + 540.0) % 360.0 - 180.0
    assert 60.0 <= diff <= 120.0, f"expected ~+90deg shift, got {diff:.1f}deg"

    assert shifted.hue_shift == 90.0
    assert contrast_ratio(shifted.foreground, shifted.background) >= 7.0
    assert contrast_ratio(shifted.on_accent, shifted.accent) >= 4.5
    assert contrast_ratio(shifted.on_accent, shifted.accent_hover) >= 4.5
    assert contrast_ratio(shifted.on_accent, shifted.accent_active) >= 4.5
    assert contrast_ratio(shifted.muted, shifted.background) >= 4.5
    assert contrast_ratio(shifted.muted, shifted.card_bg) >= 4.5

    # Explicit accent_override stays intact even when hue_shift is non-zero
    overridden = extract_palette(wp, mode="dark", accent_override="#ff4466", hue_shift=90.0)
    _, _, h_req = rgb_to_oklch(hex_to_rgb("#ff4466"))
    _, _, h_got = rgb_to_oklch(hex_to_rgb(overridden.accent))
    ov_diff = abs((h_got - h_req + 540.0) % 360.0 - 180.0)
    assert ov_diff <= 5.0
    assert overridden.hue_shift == 90.0

    # build_palette_from_colors also applies hue_shift when called directly
    built = build_palette_from_colors(accent="#3b82f6", background_seed="#1e293b", mode="dark", hue_shift=90.0)
    built_base = build_palette_from_colors(accent="#3b82f6", background_seed="#1e293b", mode="dark", hue_shift=0.0)
    _, _, hb0 = rgb_to_oklch(hex_to_rgb(built_base.accent))
    _, _, hb1 = rgb_to_oklch(hex_to_rgb(built.accent))
    b_diff = (hb1 - hb0 + 540.0) % 360.0 - 180.0
    assert 60.0 <= b_diff <= 120.0
    assert built.hue_shift == 90.0


def test_hue_shift_roundtrips_toml_and_config(sample_wallpapers: dict[str, Path], tmp_path: Path) -> None:
    pal = extract_palette(sample_wallpapers["ocean_forest"], hue_shift=-45.5)
    toml_text = pal.to_colors_toml()
    assert "hue_shift = -45.5" in toml_text
    restored = Palette.from_colors_toml(toml_text)
    assert restored.hue_shift == -45.5
    # Must NOT double-rotate colors when loading back from colors.toml
    assert restored.accent == pal.accent
    assert restored.background == pal.background
    assert restored.window_bg == pal.window_bg
    assert restored.card_bg == pal.card_bg
    assert restored.folder_body == pal.folder_body

    cfg_path = tmp_path / "config.toml"
    cfg = PigmintConfig(hue_shift=135.25)
    cfg.save(cfg_path)
    loaded = PigmintConfig.load(cfg_path)
    assert loaded.hue_shift == 135.25

    cfg_clamped = PigmintConfig(hue_shift=999.0).validate()
    assert cfg_clamped.hue_shift == 180.0
    cfg_clamped_neg = PigmintConfig(hue_shift=-250.0).validate()
    assert cfg_clamped_neg.hue_shift == -180.0


def test_from_colors_toml_minimal_omarchy_dark_and_light() -> None:
    dark_omarchy = """
accent = "#7aa2f7"
background = "#1a1b26"
foreground = "#c0caf5"
color0 = "#15161e"
color1 = "#f7768e"
color2 = "#9ece6a"
color3 = "#e0af68"
color4 = "#7aa2f7"
color5 = "#bb9af7"
color6 = "#7dcfff"
color7 = "#a9b1d6"
color8 = "#414868"
color9 = "#f7768e"
color10 = "#9ece6a"
color11 = "#e0af68"
color12 = "#7aa2f7"
color13 = "#bb9af7"
color14 = "#7dcfff"
color15 = "#c0caf5"
"""
    pal_dark = Palette.from_colors_toml(dark_omarchy)
    assert pal_dark.mode == "dark"
    assert pal_dark.accent == "#7aa2f7"
    assert pal_dark.background == "#1a1b26"
    assert pal_dark.foreground == "#c0caf5"
    assert pal_dark.window_bg == "#1a1b26"
    assert pal_dark.color1 == "#f7768e"
    assert pal_dark.red == "#f7768e"
    assert pal_dark.hue_shift == 0.0
    assert pal_dark.cursor == pal_dark.accent
    assert pal_dark.selection_background == pal_dark.accent
    for token in (
        "window_bg",
        "panel_bg",
        "sidebar_bg",
        "header_bg",
        "view_bg",
        "card_bg",
        "dialog_bg",
        "border",
        "folder_body",
        "folder_tab",
        "folder_symbol",
        "on_accent",
        "muted",
        "secondary",
        "tertiary",
    ):
        val = getattr(pal_dark, token)
        assert val.startswith("#") and len(val) == 7
    assert contrast_ratio(pal_dark.muted, pal_dark.background) >= 4.5
    assert contrast_ratio(pal_dark.muted, pal_dark.card_bg) >= 4.5
    assert contrast_ratio(pal_dark.on_accent, pal_dark.accent) >= 4.5
    assert contrast_ratio(pal_dark.on_accent, pal_dark.accent_hover) >= 4.5
    assert contrast_ratio(pal_dark.on_accent, pal_dark.accent_active) >= 4.5

    light_omarchy = """
accent = "#1e66f5"
background = "#eff1f5"
foreground = "#4c4f69"
cursor = "#dc8a78"
selection_background = "#acb0be"
selection_foreground = "#4c4f69"
color0 = "#5c5f77"
color1 = "#d20f39"
color2 = "#40a02b"
color3 = "#df8e1d"
color4 = "#1e66f5"
color5 = "#ea76cb"
color6 = "#179299"
color7 = "#acb0be"
color8 = "#6c6f85"
color9 = "#d20f39"
color10 = "#40a02b"
color11 = "#df8e1d"
color12 = "#1e66f5"
color13 = "#ea76cb"
color14 = "#179299"
color15 = "#bcc0cc"
"""
    pal_light = Palette.from_colors_toml(light_omarchy)
    assert pal_light.mode == "light"
    assert pal_light.accent == "#1e66f5"
    assert pal_light.background == "#eff1f5"
    assert pal_light.foreground == "#4c4f69"
    assert pal_light.cursor == "#dc8a78"
    assert pal_light.selection_background == "#acb0be"
    assert pal_light.selection_foreground == "#4c4f69"
    assert contrast_ratio(pal_light.muted, pal_light.background) >= 4.5
    assert contrast_ratio(pal_light.muted, pal_light.card_bg) >= 4.5
    assert contrast_ratio(pal_light.on_accent, pal_light.accent) >= 4.5
    assert contrast_ratio(pal_light.on_accent, pal_light.accent_hover) >= 4.5
    assert contrast_ratio(pal_light.on_accent, pal_light.accent_active) >= 4.5


def test_from_colors_toml_missing_required_raises() -> None:
    import pytest

    with pytest.raises(ValueError, match="missing"):
        Palette.from_colors_toml('accent = "#ff0000"\nbackground = "#111111"\n')
