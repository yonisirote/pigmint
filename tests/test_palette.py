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


def test_extract_palette_cache_hit_and_invalidation(tmp_path: Path, monkeypatch) -> None:
    import os
    from pigmint import palette as palette_mod

    wp = tmp_path / "cached.png"
    Image.new("RGB", (64, 64), (20, 80, 220)).save(wp)

    calls = 0
    real_sample = palette_mod._sample_image

    def counting_sample(image_path: str | Path, max_dim: int = 160):
        nonlocal calls
        calls += 1
        return real_sample(image_path, max_dim=max_dim)

    monkeypatch.setattr(palette_mod, "_sample_image", counting_sample)
    palette_mod._CLUSTER_CACHE.clear()

    pal1 = extract_palette(wp, mode="dark", extract_mode="vibrant")
    assert calls == 1

    # Identical call must hit cache and return identical palette
    pal2 = extract_palette(wp, mode="dark", extract_mode="vibrant")
    assert calls == 1
    assert pal2 == pal1

    # Different theme parameters must also reuse cached clusters without re-decoding
    pal_shifted = extract_palette(wp, mode="light", extract_mode="pastel", saturation=1.2, hue_shift=45.0)
    assert calls == 1
    assert pal_shifted.mode == "light"
    assert pal_shifted.hue_shift == 45.0

    # Updating file content + mtime_ns must invalidate cache
    st_before = wp.stat()
    Image.new("RGB", (96, 96), (220, 60, 20)).save(wp)
    new_mtime_ns = st_before.st_mtime_ns + 1_000_000_000
    os.utime(wp, ns=(new_mtime_ns, new_mtime_ns))

    pal3 = extract_palette(wp, mode="dark", extract_mode="vibrant")
    assert calls == 2
    assert pal3.accent != pal1.accent


def test_pigmint_paths_cache_dir_and_backwards_compat(tmp_path: Path, monkeypatch) -> None:
    from pigmint.state import PigmintPaths

    home = tmp_path / "home"
    custom_cache = tmp_path / "custom_cache"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CACHE_HOME", str(custom_cache))

    paths = PigmintPaths.from_env(home_override=home)
    assert paths.cache_dir == custom_cache / "pigmint"
    paths.ensure_dirs()
    assert paths.cache_dir.is_dir()

    # Backwards-compatible construction without cache_dir
    legacy = PigmintPaths(
        home=home,
        config_dir=home / ".config" / "pigmint",
        state_dir=home / ".local" / "state" / "pigmint",
        data_dir=home / ".local" / "share" / "pigmint",
        themes_dir=home / ".themes",
        icons_dir=home / ".icons",
    )
    assert legacy.cache_dir == home / ".cache" / "pigmint"


def test_gsettings_client_gio_acceleration_and_fallback(monkeypatch) -> None:
    from pigmint.gsettings import GSettingsClient

    synced = 0
    store: dict[tuple[str, str], tuple[str, object]] = {
        ("org.example.app", "name"): ("s", "Mint-Y-Dark"),
        ("org.example.app", "enabled"): ("b", True),
    }

    class FakeVariantType:
        def __init__(self, t: str) -> None:
            self._t = t

        def dup_string(self) -> str:
            return self._t

    class FakeVariant:
        def __init__(self, t: str, val: object) -> None:
            self._t = t
            self._val = val

        def get_type_string(self) -> str:
            return self._t

        def get_string(self) -> str:
            return str(self._val)

        def print_(self, annotate: bool) -> str:
            assert annotate is False
            if self._t == "b":
                return "true" if self._val else "false"
            return str(self._val)

    class FakeKey:
        def __init__(self, t: str) -> None:
            self._t = t

        def get_value_type(self) -> FakeVariantType:
            return FakeVariantType(self._t)

    class FakeSchema:
        def __init__(self, schema: str) -> None:
            self._schema = schema

        def has_key(self, key: str) -> bool:
            return (self._schema, key) in store

        def get_key(self, key: str) -> FakeKey:
            return FakeKey(store[(self._schema, key)][0])

    class FakeSettings:
        def __init__(self, schema: str) -> None:
            self._schema = schema

        @classmethod
        def new(cls, schema: str) -> "FakeSettings":
            return cls(schema)

        @staticmethod
        def sync() -> None:
            nonlocal synced
            synced += 1

        def get_value(self, key: str) -> FakeVariant:
            t, v = store[(self._schema, key)]
            return FakeVariant(t, v)

        def set_string(self, key: str, value: str) -> bool:
            store[(self._schema, key)] = ("s", value)
            return True

        def set_value(self, key: str, variant: FakeVariant) -> bool:
            store[(self._schema, key)] = (variant._t, variant._val)
            return True

    class FakeSchemaSource:
        @staticmethod
        def lookup(schema: str, recursive: bool) -> FakeSchema | None:
            assert recursive is True
            return FakeSchema(schema) if any(s == schema for s, _ in store) else None

    class FakeGio:
        Settings = FakeSettings

    class FakeGLib:
        class Variant:
            @staticmethod
            def parse(vtype: FakeVariantType, text: str, limit, endptr) -> FakeVariant:
                if vtype.dup_string() == "b":
                    return FakeVariant("b", text == "true")
                return FakeVariant(vtype.dup_string(), text)

    client = GSettingsClient()
    client._gio_loaded = True
    client._gio = FakeGio
    client._glib = FakeGLib
    client._schema_source = FakeSchemaSource()

    # Fail if subprocess is unexpectedly invoked during Gio hits
    def fail_run(*args, **kwargs):
        raise AssertionError(f"subprocess fallback should not run: {args}")

    monkeypatch.setattr(client, "_run", fail_run)

    assert client.has_schema("org.example.app") is True
    assert client.get("org.example.app", "name") == "Mint-Y-Dark"
    assert client.get("org.example.app", "enabled") == "true"
    assert client.set("org.example.app", "name", "Pigmint-Dark") is True
    assert client.set("org.example.app", "enabled", "false") is True
    assert synced == 2
    assert client.get("org.example.app", "name") == "Pigmint-Dark"
    assert client.get("org.example.app", "enabled") == "false"

    # Fallback when Gio lookup returns None
    sub_calls: list[list[str]] = []

    def fake_run(args, input_text=None):
        sub_calls.append(args)
        if args[1] == "list-schemas":
            return 0, "org.fallback.only", ""
        if args[1] == "get":
            return 0, "'fallback-value'", ""
        return 0, "", ""

    client._gsettings_bin = "/usr/bin/gsettings"
    monkeypatch.setattr(client, "_run", fake_run)
    assert client.has_schema("org.fallback.only") is True
    assert client.get("org.fallback.only", "k") == "fallback-value"
    assert client.set("org.fallback.only", "k", "v") is True
    assert len(sub_calls) == 3


def test_dark_vibe_captures_ambient_richness_and_focal_accent(tmp_path: Path) -> None:
    """Rich chromatic dark wallpapers keep atmospheric surface tint and pick small glowing focal accents."""
    from pigmint.oklab import hex_to_rgb, rgb_to_oklch

    # 1. Moody indigo night with a small luminous cyan eclipse ring (~2.5% area)
    eclipse = Image.new("RGB", (200, 120), (26, 30, 48))
    for y in range(48, 72):
        for x in range(88, 112):
            if 64 <= (x - 100) ** 2 + (y - 60) ** 2 <= 144:
                eclipse.putpixel((x, y), (110, 208, 240))
    eclipse_path = tmp_path / "eclipse.png"
    eclipse.save(eclipse_path)

    # 2. Rich cobalt twilight backdrop vs pure neutral charcoal for surface-chroma comparison
    twilight = Image.new("RGB", (200, 120), (32, 54, 112))
    for y in range(48, 72):
        for x in range(88, 112):
            twilight.putpixel((x, y), (235, 138, 54))
    twilight_path = tmp_path / "twilight.png"
    twilight.save(twilight_path)

    charcoal = Image.new("RGB", (200, 120), (34, 34, 34))
    for y in range(48, 72):
        for x in range(88, 112):
            charcoal.putpixel((x, y), (180, 180, 180))
    charcoal_path = tmp_path / "charcoal.png"
    charcoal.save(charcoal_path)

    pal_eclipse = extract_palette(eclipse_path, mode="dark")
    pal_twilight = extract_palette(twilight_path, mode="dark")
    pal_charcoal = extract_palette(charcoal_path, mode="dark")

    bg_L, _, _ = rgb_to_oklch(hex_to_rgb(pal_eclipse.background))
    tw_L, tw_C, _ = rgb_to_oklch(hex_to_rgb(pal_twilight.background))
    _, ch_C, _ = rgb_to_oklch(hex_to_rgb(pal_charcoal.background))
    acc_L, acc_C, acc_H = rgb_to_oklch(hex_to_rgb(pal_eclipse.accent))

    # Comfortable dark surface lightness (not pitch black) and noticeably richer chroma on chromatic wallpapers
    assert 0.21 <= bg_L <= 0.265
    assert 0.21 <= tw_L <= 0.265
    assert tw_C >= 0.024
    assert tw_C > ch_C + 0.010
    # Accent captures the glowing cyan ring (H ~ 195°-250°), not the dull dark indigo sky
    assert 195.0 <= acc_H <= 250.0
    assert acc_C >= 0.07
    assert acc_L >= 0.55

    # Sidebar vs view elevation separation in dark mode (crisp Nemo / IDE pane layering)
    sb_L = rgb_to_oklch(hex_to_rgb(pal_eclipse.sidebar_bg))[0]
    vw_L = rgb_to_oklch(hex_to_rgb(pal_eclipse.view_bg))[0]
    assert vw_L - sb_L >= 0.020


def test_monochrome_wallpaper_stays_neutral_while_muted_nature_keeps_hue(tmp_path: Path) -> None:
    """Pure B&W / matte-black wallpapers stay sleek graphite+silver; foggy muted photos keep hue."""
    from pigmint.oklab import hex_to_rgb, rgb_to_oklch
    from pigmint.targets.browsers import _chromium_policy_color

    # 1. Pure monochrome dark ocean texture (zero chroma, C == 0.0)
    bw = Image.new("RGB", (160, 100), (14, 14, 14))
    for y in range(100):
        v = 8 + (y % 24)
        for x in range(160):
            bw.putpixel((x, y), (v, v, v))
    bw_path = tmp_path / "matte_black.png"
    bw.save(bw_path)

    pal_bw = extract_palette(bw_path, mode="auto")
    assert pal_bw.mode == "dark"
    _, bg_c, _ = rgb_to_oklch(hex_to_rgb(pal_bw.background))
    _, acc_c, _ = rgb_to_oklch(hex_to_rgb(pal_bw.accent))
    _, fld_c, _ = rgb_to_oklch(hex_to_rgb(pal_bw.folder_body))
    _, chr_c, _ = rgb_to_oklch(hex_to_rgb(_chromium_policy_color(pal_bw)))
    assert bg_c < 0.006
    assert acc_c < 0.015
    assert fld_c < 0.015
    assert chr_c < 0.006

    # 2. Foggy muted sage forest (subtle real chroma C ~ 0.018) keeps green/sage hue
    fog = Image.new("RGB", (160, 100), (52, 66, 62))
    for y in range(50):
        for x in range(160):
            fog.putpixel((x, y), (132, 146, 138))
    fog_path = tmp_path / "everforest_fog.png"
    fog.save(fog_path)

    pal_fog = extract_palette(fog_path, mode="dark")
    _, fog_acc_c, fog_acc_h = rgb_to_oklch(hex_to_rgb(pal_fog.accent))
    assert fog_acc_c >= 0.055
    assert 125.0 <= fog_acc_h <= 185.0


def test_cohesive_gradient_sky_beats_single_muddy_shadow_cluster(tmp_path: Path) -> None:
    """Split multi-band blue sky gradients aggregate cohesively instead of losing to brown rocks."""
    from pigmint.oklab import hex_to_rgb, rgb_to_oklch

    # 60% multi-band blue sky gradient + 40% uniform dark brown rock band
    img = Image.new("RGB", (180, 120), (62, 56, 46))
    for y in range(72):
        t = y / 71.0
        r = int(42 + 48 * t)
        g = int(72 + 54 * t)
        b = int(128 + 56 * t)
        for x in range(180):
            img.putpixel((x, y), (r, g, b))
    p = tmp_path / "alpine_sky.png"
    img.save(p)

    pal = extract_palette(p, mode="dark")
    _, bg_c, bg_h = rgb_to_oklch(hex_to_rgb(pal.background))
    # Backdrop must stay in the cool blue sky sector (~220°-280°), NOT brown rock (~60°-100°)
    assert 215.0 <= bg_h <= 285.0
    assert bg_c >= 0.015


def test_omarchy_vibe_tinted_foreground_and_airy_dark_surface_range() -> None:
    """Chromatic themes tint foreground subtly (WCAG AAA) and adapt dark lightness to backdrop."""
    from pigmint.oklab import contrast_ratio, hex_to_rgb, rgb_to_oklch
    from pigmint.palette import build_palette_from_colors

    # 1. Pitch-dark backdrop vs airy misty backdrop (Everforest/Nord)
    deep = build_palette_from_colors(accent="#7aa2f7", background_seed="#121420", mode="dark")
    airy = build_palette_from_colors(accent="#709f80", background_seed="#4a5e68", mode="dark")
    deep_L = rgb_to_oklch(hex_to_rgb(deep.background))[0]
    airy_L = rgb_to_oklch(hex_to_rgb(airy.background))[0]
    assert 0.195 <= deep_L <= 0.225
    assert 0.255 <= airy_L <= 0.290
    assert airy_L - deep_L >= 0.045

    # 2. Atmospheric tinted foreground in both dark and light mode, preserving >= 8.5:1 AAA contrast
    dark_fg_L, dark_fg_C, _ = rgb_to_oklch(hex_to_rgb(airy.foreground))
    assert 0.85 <= dark_fg_L <= 0.92
    assert dark_fg_C >= 0.012
    assert contrast_ratio(airy.foreground, airy.background) >= 8.5

    light_warm = build_palette_from_colors(accent="#2d3f72", background_seed="#e8cca9", mode="light")
    light_fg_L, light_fg_C, _ = rgb_to_oklch(hex_to_rgb(light_warm.foreground))
    assert 0.26 <= light_fg_L <= 0.36
    assert light_fg_C >= 0.014
    assert contrast_ratio(light_warm.foreground, light_warm.background) >= 8.5

    # 3. Light-mode ANSI colors stay crisp and contrast-checked (not murky L < 0.45)
    for role in ("red", "green", "blue", "magenta", "cyan"):
        col = getattr(light_warm, role)
        assert contrast_ratio(col, light_warm.background) >= 4.5
        assert rgb_to_oklch(hex_to_rgb(col))[1] >= 0.085

    # 4. Light-mode darkened yellows warm toward rich antique gold instead of muddy olive
    sunflower_light = build_palette_from_colors(accent="#f5c400", background_seed="#fef9e2", mode="light")
    _, _, acc_h = rgb_to_oklch(hex_to_rgb(sunflower_light.accent))
    _, _, yel_h = rgb_to_oklch(hex_to_rgb(sunflower_light.yellow))
    assert 68.0 <= acc_h <= 88.0
    assert 68.0 <= yel_h <= 83.0
    assert contrast_ratio(sunflower_light.yellow, sunflower_light.background) >= 4.5


def test_achromatic_all_extract_modes_and_monochrome_single_hue_harmony(tmp_path: Path) -> None:
    """Grayscale wallpapers stay neutral across ALL extract modes; monochrome mode unifies surface hue."""
    from pigmint.oklab import hex_to_rgb, rgb_to_oklch
    from pigmint.palette import EXTRACT_MODES, _hue_dist

    bw = Image.new("RGB", (120, 80), (18, 18, 18))
    bw_path = tmp_path / "pure_bw.png"
    bw.save(bw_path)
    for em in EXTRACT_MODES:
        pal = extract_palette(bw_path, mode="dark", extract_mode=em)
        _, bg_c, _ = rgb_to_oklch(hex_to_rgb(pal.background))
        _, acc_c, _ = rgb_to_oklch(hex_to_rgb(pal.accent))
        assert bg_c < 0.006, f"{em} invented surface tint on B&W: {pal.background}"
        assert acc_c < 0.015, f"{em} invented chromatic accent on B&W: {pal.accent}"

    # Two-tone wallpaper (blue sky + orange horizon) in monochrome mode stays tonal single-hue
    twotone = Image.new("RGB", (160, 100), (28, 48, 108))
    for y in range(60, 100):
        for x in range(160):
            twotone.putpixel((x, y), (235, 138, 54))
    tt_path = tmp_path / "dusk_twotone.png"
    twotone.save(tt_path)
    mono = extract_palette(tt_path, mode="dark", extract_mode="monochrome")
    _, bg_c, bg_h = rgb_to_oklch(hex_to_rgb(mono.background))
    _, _, acc_h = rgb_to_oklch(hex_to_rgb(mono.accent))
    assert bg_c <= 0.015
    assert _hue_dist(bg_h, acc_h) <= 12.0
