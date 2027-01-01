"""Isolated unit tests for all Mint system targets, engine lifecycle, and watcher."""

from __future__ import annotations

import json
import os
import re
import signal
import socket
import subprocess
from pathlib import Path
from typing import Dict

from PIL import Image

from pigmint.config import PigmintConfig
from pigmint.engine import PigmintEngine
from pigmint.gsettings import FakeGSettingsClient
from pigmint.oklab import RGB, hex_to_rgb
from pigmint.palette import extract_palette
from pigmint.state import PigmintPaths, load_state
from pigmint.targets.apps import _strip_jsonc
from pigmint.targets.browsers import (
    _refresh_running_chromium_policies,
    apply_chromium,
    apply_firefox,
    cleanup_firefox,
)
from pigmint.targets.cinnamon_gtk import _gtk3_override_css, remap_css_colors, remap_png_accent
from pigmint.targets.icons import (
    _ICON_CACHE_VERSION,
    _collect_inherited_places_dirs,
    _hue_in_band,
    _icon_cache_key,
    _read_theme_inherits,
    _recolor_folder_png,
    _recolor_folder_svg,
    discover_icon_bases,
)
from pigmint.watcher import WallpaperWatcher, parse_picture_uri


def test_css_remapper_shifts_green_preserves_shadows_and_semantic_red(
    sample_wallpapers: dict[str, Path],
) -> None:
    pal = extract_palette(sample_wallpapers["sunset_cyber"], accent_override="#3d7bff")
    css = (
        ".btn { background-color: #35a854; }\n"
        ".panel { background-color: #222226; box-shadow: 0 2px 4px rgba(0, 0, 0, 0.40); }\n"
        ".err { color: #e82127; }\n"
    )
    cache: Dict[str, RGB] = {}
    out = remap_css_colors(css, pal, cache)
    assert "#35a854" not in out
    assert "rgba(0, 0, 0, 0.40)" in out  # translucent shadow kept untouched
    assert "#e82127" in out  # semantic red preserved


def test_full_engine_apply_slot_alternation_and_reset(
    sample_wallpapers: dict[str, Path],
    isolated_paths: PigmintPaths,
    fake_gsettings: FakeGSettingsClient,
    synthetic_mint_themes: Path,
    synthetic_mint_icons: Path,
) -> None:
    # Seed Firefox, Chromium, VS Code, and custom template in isolated HOME
    ff_prof = isolated_paths.home / ".mozilla" / "firefox" / "abc123.default-release"
    ff_prof.mkdir(parents=True)
    (isolated_paths.home / ".mozilla" / "firefox" / "profiles.ini").write_text(
        "[Profile0]\nName=default-release\nIsRelative=1\nPath=abc123.default-release\nDefault=1\n",
        encoding="utf-8",
    )
    (ff_prof / "user.js").write_text('user_pref("browser.startup.homepage", "about:home");\n', encoding="utf-8")

    # Chromium unlocked profile
    chrom_def = isolated_paths.config_dir.parent / "chromium" / "Default"
    chrom_def.mkdir(parents=True)
    (chrom_def / "Preferences").write_text(json.dumps({"browser": {"theme": {}}}), encoding="utf-8")

    # VS Code config
    vsc_user = isolated_paths.config_dir.parent / "Code" / "User"
    vsc_user.mkdir(parents=True)
    (vsc_user / "settings.json").write_text('{\n  // user comment\n  "editor.fontSize": 14,\n}\n', encoding="utf-8")

    # Custom user template & hook
    custom_out = isolated_paths.home / "my_custom_app.conf"
    (isolated_paths.user_templates_dir / "custom.conf.tpl").write_text(
        f"# pigmint-output: {custom_out}\n" + "color={{ accent }}\n",
        encoding="utf-8",
    )
    hook_marker = isolated_paths.home / "hook_ran.txt"
    hook = isolated_paths.hooks_dir / "10-test.sh"
    hook.write_text(f"#!/bin/sh\nprintf '%s' \"$PIGMINT_ACCENT\" > '{hook_marker}'\n", encoding="utf-8")
    hook.chmod(0o755)

    engine = PigmintEngine(
        paths=isolated_paths,
        config=PigmintConfig(),
        gsettings=fake_gsettings,
        system_themes_dir=synthetic_mint_themes,
        system_icons_dir=synthetic_mint_icons,
    )

    # First apply -> generation 1
    rep1 = engine.apply(sample_wallpapers["sunset_cyber"])
    assert rep1.ok
    assert rep1.theme_name == "Pigmint-1"
    assert rep1.icon_theme_name == "Pigmint-Icons-1"
    assert fake_gsettings.get("org.cinnamon.theme", "name") == "Pigmint-1"
    assert fake_gsettings.get("org.cinnamon.desktop.interface", "gtk-theme") == "Pigmint-1"
    assert fake_gsettings.get("org.cinnamon.desktop.interface", "icon-theme") == "Pigmint-Icons-1"
    assert fake_gsettings.get("org.x.editor.preferences.editor", "scheme") == "pigmint"
    assert fake_gsettings.get("org.x.apps.portal", "color-scheme") == "prefer-dark"
    assert (isolated_paths.themes_dir / "Pigmint-1" / "cinnamon" / "cinnamon.css").is_file()
    assert (isolated_paths.themes_dir / "Pigmint").resolve() == (isolated_paths.themes_dir / "Pigmint-1").resolve()

    # Check Mint-Y folder PNG was recolored away from Mint green
    recolored_png = isolated_paths.icons_dir / "Pigmint-Icons-1" / "places" / "48" / "folder.png"
    assert recolored_png.is_file()
    with Image.open(recolored_png) as im:
        assert im.getpixel((0, 0))[:3] != (110, 178, 92)
    assert (isolated_paths.icons_dir / "Pigmint-Icons-1" / "places" / "48" / "inode-directory.png").is_symlink()

    # Check GNOME Terminal profile created and themed
    gt_list = fake_gsettings.dconf_read("/org/gnome/terminal/legacy/profiles:/list")
    assert gt_list is not None and len(gt_list) > 5

    # Check Firefox, Chromium, VS Code, Xed, custom template, and hook
    assert "PIGMINT START" in (ff_prof / "user.js").read_text(encoding="utf-8")
    assert "about:home" in (ff_prof / "user.js").read_text(encoding="utf-8")
    assert '@import url("pigmint-chrome.css")' in (ff_prof / "chrome" / "userChrome.css").read_text(encoding="utf-8")

    chrom_prefs = json.loads((chrom_def / "Preferences").read_text(encoding="utf-8"))
    assert "user_color2" in chrom_prefs["browser"]["theme"]

    vsc_text = (vsc_user / "settings.json").read_text(encoding="utf-8")
    assert "// user comment" in vsc_text
    vsc_settings = json.loads(_strip_jsonc(vsc_text))
    assert vsc_settings["workbench.colorTheme"] == "Pigmint"
    assert vsc_settings["editor.fontSize"] == 14

    assert custom_out.read_text(encoding="utf-8").strip() == f"color={rep1.palette.accent}"
    assert hook_marker.read_text(encoding="utf-8") == rep1.palette.accent

    # Second apply -> generation 2 (hot-reload + prunes generation 1) + light mode
    rep2 = engine.apply(sample_wallpapers["nordic_snow"])
    assert rep2.ok
    assert rep2.theme_name == "Pigmint-2"
    assert rep2.icon_theme_name == "Pigmint-Icons-2"
    assert not (isolated_paths.themes_dir / "Pigmint-1").exists()
    assert not (isolated_paths.icons_dir / "Pigmint-Icons-1").exists()
    assert rep2.palette.mode == "light"
    assert fake_gsettings.get("org.x.apps.portal", "color-scheme") == "prefer-light"

    # Save & load theme
    saved_dir = engine.save_theme("winter")
    assert (saved_dir / "colors.toml").is_file()
    assert "winter" in engine.list_saved_themes()

    # Undo reverts to sunset_cyber
    rep_undo = engine.undo()
    assert rep_undo is not None
    assert Path(rep_undo.palette.wallpaper).name == "sunset_cyber.png"

    # Reset restores pre-Pigmint defaults and removes marker blocks cleanly
    reset_res = engine.reset()
    assert fake_gsettings.get("org.cinnamon.theme", "name") == "Mint-Y-Dark"
    assert fake_gsettings.get("org.cinnamon.desktop.interface", "icon-theme") == "Mint-Y"
    assert fake_gsettings.get("org.x.editor.preferences.editor", "scheme") == "oblivion"
    assert "PIGMINT START" not in (ff_prof / "user.js").read_text(encoding="utf-8")
    assert "about:home" in (ff_prof / "user.js").read_text(encoding="utf-8")
    assert not (ff_prof / "chrome" / "pigmint-chrome.css").exists()
    assert str(ff_prof / "user.js") in reset_res["cleaned_files"]
    assert not any(p.name.startswith("Pigmint-") for p in isolated_paths.themes_dir.iterdir())
    assert not any(p.name.startswith("Pigmint-Icons-") for p in isolated_paths.icons_dir.iterdir())


def test_icons_svg_fallback_and_chromium_lock_safety(
    sample_wallpapers: dict[str, Path],
    isolated_paths: PigmintPaths,
    fake_gsettings: FakeGSettingsClient,
    tmp_path: Path,
) -> None:
    # No system Mint-Y themes or icons -> SVG fallback must succeed
    engine = PigmintEngine(
        paths=isolated_paths,
        config=PigmintConfig(),
        gsettings=fake_gsettings,
        system_themes_dir=tmp_path / "missing_themes",
        system_icons_dir=tmp_path / "missing_icons",
    )
    rep = engine.apply(sample_wallpapers["ocean_forest"], only_targets=("cinnamon_gtk", "icons"))
    assert rep.ok
    assert (isolated_paths.icons_dir / "Pigmint-Icons-1" / "scalable" / "places" / "folder.svg").is_file()

    # Chromium SingletonLock prevents mutating Preferences while running
    chrom_dir = isolated_paths.config_dir.parent / "chromium"
    (chrom_dir / "Default").mkdir(parents=True)
    orig_pref = json.dumps({"browser": {"theme": {"marker": "untouched"}}})
    (chrom_dir / "Default" / "Preferences").write_text(orig_pref, encoding="utf-8")
    (chrom_dir / "SingletonLock").symlink_to("host-123")

    pal = extract_palette(sample_wallpapers["ocean_forest"])
    from pigmint.targets.base import TargetContext

    pol_dir = tmp_path / "etc_chromium_policy"
    pol_dir.mkdir(exist_ok=True)
    ctx = TargetContext(
        palette=pal,
        paths=isolated_paths,
        config=PigmintConfig(),
        gsettings=fake_gsettings,
        slot="A",
        icon_slot="A",
    )
    res = apply_chromium(ctx)
    assert res.status == "applied"
    assert (pol_dir / "pigmint-color.json").is_file()
    assert (chrom_dir / "Default" / "Preferences").read_text(encoding="utf-8") == orig_pref


def test_watcher_uri_parsing_and_loop_prevention(
    sample_wallpapers: dict[str, Path],
    isolated_paths: PigmintPaths,
    fake_gsettings: FakeGSettingsClient,
    tmp_path: Path,
) -> None:
    spaced = tmp_path / "my wallpaper file.png"
    spaced.write_bytes(sample_wallpapers["sunset_cyber"].read_bytes())

    parsed = parse_picture_uri(f"picture-uri: 'file://{str(spaced).replace(' ', '%20')}'")
    assert parsed == spaced

    engine = PigmintEngine(
        paths=isolated_paths,
        config=PigmintConfig(),
        gsettings=fake_gsettings,
        system_themes_dir=tmp_path / "no_themes",
        system_icons_dir=tmp_path / "no_icons",
    )
    watcher = WallpaperWatcher(engine)
    assert watcher.handle_uri_event(spaced.as_uri()) is True
    # Identical repeated event must be suppressed to avoid loops
    assert watcher.handle_uri_event(spaced.as_uri()) is False
    # Switching to another wallpaper triggers apply
    assert watcher.handle_uri_event(sample_wallpapers["ocean_forest"].as_uri()) is True
    assert Path(load_state(isolated_paths)["wallpaper"]).name == "ocean_forest.png"


def test_helium_multiprofile_and_ghostty_autowire_and_reset(
    sample_wallpapers: dict[str, Path],
    isolated_paths: PigmintPaths,
    fake_gsettings: FakeGSettingsClient,
    tmp_path: Path,
) -> None:
    xdg_config = isolated_paths.config_dir.parent

    # Seed Helium with Default + Profile 1
    helium_root = xdg_config / "net.imput.helium"
    (helium_root / "Default").mkdir(parents=True)
    (helium_root / "Profile 1").mkdir(parents=True)
    (helium_root / "Default" / "Preferences").write_text(json.dumps({"browser": {}}), encoding="utf-8")
    (helium_root / "Profile 1" / "Preferences").write_text(json.dumps({"browser": {"theme": {}}}), encoding="utf-8")

    # Seed Ghostty config with existing user settings
    ghostty_dir = xdg_config / "ghostty"
    ghostty_dir.mkdir(parents=True)
    ghostty_cfg = ghostty_dir / "config"
    ghostty_cfg.write_text("font-size = 13\ncursor-style = block\n", encoding="utf-8")

    engine = PigmintEngine(
        paths=isolated_paths,
        config=PigmintConfig(),
        gsettings=fake_gsettings,
        system_themes_dir=tmp_path / "no_themes",
        system_icons_dir=tmp_path / "no_icons",
    )
    rep1 = engine.apply(sample_wallpapers["sunset_cyber"], only_targets=("terminals", "chromium"))
    assert rep1.ok

    # Helium assertions
    chrom_res = next(r for r in rep1.results if r.name == "chromium")
    assert "Helium" in chrom_res.message
    for prof_name in ("Default", "Profile 1"):
        prefs = json.loads((helium_root / prof_name / "Preferences").read_text(encoding="utf-8"))
        theme = prefs["browser"]["theme"]
        assert "user_color2" in theme
        assert theme["color_variant2"] == 2
        assert theme["color_scheme2"] == 2  # dark mode

    # Ghostty assertions (idempotent across second apply)
    ghostty_theme = ghostty_dir / "themes" / "pigmint"
    assert ghostty_theme.is_file()
    theme_txt = ghostty_theme.read_text(encoding="utf-8")
    assert f"background = {rep1.palette.background}" in theme_txt
    assert f"split-divider-color = {rep1.palette.border}" in theme_txt
    cfg_txt = ghostty_cfg.read_text(encoding="utf-8")
    assert "font-size = 13" in cfg_txt
    assert cfg_txt.count("theme = pigmint") == 1

    rep2 = engine.apply(sample_wallpapers["nordic_snow"], only_targets=("terminals", "chromium"))
    assert rep2.ok
    assert ghostty_cfg.read_text(encoding="utf-8").count("theme = pigmint") == 1
    prefs_light = json.loads((helium_root / "Default" / "Preferences").read_text(encoding="utf-8"))
    assert prefs_light["browser"]["theme"]["color_scheme2"] == 1  # light mode

    # Reset cleans Ghostty marker & theme file while preserving user config
    reset_res = engine.reset()
    assert str(ghostty_cfg) in reset_res["cleaned_files"]
    assert not ghostty_theme.exists()
    assert ghostty_cfg.read_text(encoding="utf-8") == "font-size = 13\ncursor-style = block\n"


def test_vscode_safety_never_wipes_malformed_and_preserves_comments_on_reset(
    sample_wallpapers: dict[str, Path],
    isolated_paths: PigmintPaths,
    fake_gsettings: FakeGSettingsClient,
    tmp_path: Path,
) -> None:
    xdg_config = isolated_paths.config_dir.parent
    code_user = xdg_config / "Code" / "User"
    code_user.mkdir(parents=True)
    codium_user = xdg_config / "VSCodium" / "User"
    codium_user.mkdir(parents=True)
    codium_ext = isolated_paths.home / ".vscode-oss" / "extensions"
    codium_ext.mkdir(parents=True)

    # Valid JSONC with comments and string containing ",}" + pre-existing colorTheme
    orig_code_settings = (
        '{\n'
        '  // keep my personal comment\n'
        '  "custom.pattern": "foo,}",\n'
        '  "workbench.colorTheme": "Default Dark Modern"\n'
        '}\n'
    )
    (code_user / "settings.json").write_text(orig_code_settings, encoding="utf-8")

    # Malformed VSCodium settings.json and extensions.json must NEVER be wiped
    malformed_settings = '{ "editor.fontSize": 14, BROKEN }\n'
    malformed_ext = '[ { broken json'
    (codium_user / "settings.json").write_text(malformed_settings, encoding="utf-8")
    (codium_ext / "extensions.json").write_text(malformed_ext, encoding="utf-8")

    engine = PigmintEngine(
        paths=isolated_paths,
        config=PigmintConfig(),
        gsettings=fake_gsettings,
        system_themes_dir=tmp_path / "no_themes",
        system_icons_dir=tmp_path / "no_icons",
    )
    rep = engine.apply(sample_wallpapers["sunset_cyber"], only_targets=("vscode",))
    assert rep.ok

    # Valid Code settings updated surgically with comment & tricky string preserved
    code_after = (code_user / "settings.json").read_text(encoding="utf-8")
    assert "// keep my personal comment" in code_after
    assert '"custom.pattern": "foo,}"' in code_after
    assert '"workbench.colorTheme": "Pigmint"' in code_after

    # Malformed VSCodium files left 100% untouched
    assert (codium_user / "settings.json").read_text(encoding="utf-8") == malformed_settings
    assert (codium_ext / "extensions.json").read_text(encoding="utf-8") == malformed_ext

    # Reset restores original Code colorTheme, keeps comment, and removes Pigmint extension dirs
    engine.reset()
    code_reset = (code_user / "settings.json").read_text(encoding="utf-8")
    assert "// keep my personal comment" in code_reset
    assert '"workbench.colorTheme": "Default Dark Modern"' in code_reset
    code_ext_dir = isolated_paths.home / ".vscode" / "extensions"
    assert not list(code_ext_dir.glob("local.pigmint-theme-*"))


def test_helium_reset_restores_original_preferences_and_clears_policy(
    sample_wallpapers: dict[str, Path],
    isolated_paths: PigmintPaths,
    fake_gsettings: FakeGSettingsClient,
    tmp_path: Path,
) -> None:
    xdg_config = isolated_paths.config_dir.parent
    helium_root = xdg_config / "net.imput.helium"
    (helium_root / "Default").mkdir(parents=True)
    (helium_root / "Profile 1").mkdir(parents=True)
    (helium_root / "Default" / "Preferences").write_text(
        json.dumps({"browser": {"theme": {"user_color2": -123456, "color_scheme2": 2}}}),
        encoding="utf-8",
    )
    (helium_root / "Profile 1" / "Preferences").write_text(
        json.dumps({"browser": {"theme": {}}}),
        encoding="utf-8",
    )
    pol_dir = tmp_path / "etc_chromium_policy"
    pol_dir.mkdir(exist_ok=True)

    engine = PigmintEngine(
        paths=isolated_paths,
        config=PigmintConfig(),
        gsettings=fake_gsettings,
        system_themes_dir=tmp_path / "no_themes",
        system_icons_dir=tmp_path / "no_icons",
    )
    rep = engine.apply(sample_wallpapers["nordic_snow"], only_targets=("chromium",))
    assert rep.ok
    assert (pol_dir / "pigmint-color.json").is_file()
    assert (isolated_paths.data_dir / "chromium-theme" / "manifest.json").is_file()

    # Reset must restore Default's original user_color2, drop keys from Profile 1, and delete policy
    engine.reset()
    def_prefs = json.loads((helium_root / "Default" / "Preferences").read_text(encoding="utf-8"))
    prof1_prefs = json.loads((helium_root / "Profile 1" / "Preferences").read_text(encoding="utf-8"))
    assert def_prefs["browser"]["theme"]["user_color2"] == -123456
    assert def_prefs["browser"]["theme"]["color_scheme2"] == 2
    assert "color_variant2" not in def_prefs["browser"]["theme"]
    assert "user_color2" not in prof1_prefs["browser"]["theme"]
    assert not (pol_dir / "pigmint-color.json").exists()
    assert not (isolated_paths.data_dir / "chromium-theme").exists()


def test_watcher_suppresses_manual_apply_and_reset_and_ignores_xml_slideshow(
    sample_wallpapers: dict[str, Path],
    isolated_paths: PigmintPaths,
    fake_gsettings: FakeGSettingsClient,
    tmp_path: Path,
) -> None:
    # Seed initial wallpaper in fake gsettings so backup captures it
    orig_wp = sample_wallpapers["ocean_forest"]
    fake_gsettings.set("org.cinnamon.desktop.background", "picture-uri", orig_wp.as_uri())

    engine = PigmintEngine(
        paths=isolated_paths,
        config=PigmintConfig(),
        gsettings=fake_gsettings,
        system_themes_dir=tmp_path / "no_themes",
        system_icons_dir=tmp_path / "no_icons",
    )
    watcher = WallpaperWatcher(engine)

    # 1. XML slideshow URI must be ignored cleanly
    xml_slideshow = tmp_path / "slideshow.xml"
    xml_slideshow.write_text("<background></background>", encoding="utf-8")
    assert watcher.handle_uri_event(xml_slideshow.as_uri()) is False

    # 2. Manual CLI/GUI apply with custom mode/accent -> watcher must NOT overwrite it
    sunset = sample_wallpapers["sunset_cyber"]
    rep = engine.apply(sunset, mode="light", accent_override="#ff00aa", only_targets=("wallpaper", "cinnamon_gtk"))
    assert rep.ok
    assert watcher.handle_uri_event(sunset.as_uri()) is False
    assert load_state(isolated_paths)["mode"] == "light"
    assert load_state(isolated_paths)["accent_override"] == "#ff00aa"

    # 3. Reset restores orig_wp -> watcher must NOT re-apply Pigmint for orig_wp!
    engine.reset()
    assert watcher.handle_uri_event(orig_wp.as_uri()) is False
    assert load_state(isolated_paths)["active_theme_name"] is None


def test_reset_without_backup_preserves_custom_themes_and_user_pigmint_dirs(
    isolated_paths: PigmintPaths,
    fake_gsettings: FakeGSettingsClient,
    tmp_path: Path,
) -> None:
    fake_gsettings.set("org.cinnamon.theme", "name", "Mint-L-Aqua")
    fake_gsettings.set("org.cinnamon.desktop.interface", "gtk-theme", "Mint-L-Aqua")
    fake_gsettings.set("org.cinnamon.desktop.interface", "icon-theme", "Mint-L")
    user_theme = isolated_paths.themes_dir / "Pigmint-Custom"
    user_theme.mkdir(parents=True)
    user_icons = isolated_paths.icons_dir / "Pigmint-Icons-Custom"
    user_icons.mkdir(parents=True)

    engine = PigmintEngine(
        paths=isolated_paths,
        config=PigmintConfig(),
        gsettings=fake_gsettings,
        system_themes_dir=tmp_path / "no_themes",
        system_icons_dir=tmp_path / "no_icons",
    )
    engine.reset()
    assert fake_gsettings.get("org.cinnamon.theme", "name") == "Mint-L-Aqua"
    assert fake_gsettings.get("org.cinnamon.desktop.interface", "gtk-theme") == "Mint-L-Aqua"
    assert fake_gsettings.get("org.cinnamon.desktop.interface", "icon-theme") == "Mint-L"
    assert user_theme.is_dir()
    assert user_icons.is_dir()


def test_gnome_terminal_preserves_existing_profile_visible_name(
    sample_wallpapers: dict[str, Path],
    isolated_paths: PigmintPaths,
    fake_gsettings: FakeGSettingsClient,
    tmp_path: Path,
) -> None:
    uuid = "11111111-1111-1111-1111-111111111111"
    fake_gsettings.dconf_write("/org/gnome/terminal/legacy/profiles:/list", f"['{uuid}']")
    fake_gsettings.dconf_write("/org/gnome/terminal/legacy/profiles:/default", f"'{uuid}'")
    fake_gsettings.set("org.gnome.Terminal.ProfilesList", "default", uuid)
    fake_gsettings.dconf_write(f"/org/gnome/terminal/legacy/profiles:/:{uuid}/visible-name", "'Work'")

    engine = PigmintEngine(
        paths=isolated_paths,
        config=PigmintConfig(),
        gsettings=fake_gsettings,
        system_themes_dir=tmp_path / "no_themes",
        system_icons_dir=tmp_path / "no_icons",
    )
    rep = engine.apply(sample_wallpapers["sunset_cyber"], only_targets=("terminals",))
    assert rep.ok
    assert fake_gsettings.dconf_read(f"/org/gnome/terminal/legacy/profiles:/:{uuid}/visible-name") == "'Work'"


def test_css_remapper_does_not_mangle_svg_ids_or_urls(
    sample_wallpapers: dict[str, Path],
) -> None:
    pal = extract_palette(sample_wallpapers["sunset_cyber"], accent_override="#3d7bff")
    svg = '<svg><defs><linearGradient id="#35a854"/></defs><rect fill="#35a854" mask="url(#35a854)"/></svg>'
    out = remap_css_colors(svg, pal, {})
    assert 'id="#35a854"' in out
    assert 'url(#35a854)' in out
    assert 'fill="#35a854"' not in out


def test_gtk3_override_css_keeps_mint_y_switch_checkbox_radio_assets(
    sample_wallpapers: dict[str, Path],
) -> None:
    pal = extract_palette(sample_wallpapers["sunset_cyber"], accent_override="#3d7bff")
    css = _gtk3_override_css(pal)
    assert "switch:checked" not in css
    assert "checkbutton check:checked" not in css
    assert "radiobutton radio:checked" not in css
    for selector, body in re.findall(r"([^{}]+)\{([^{}]*)\}", css):
        if any(token in selector for token in ("switch", "checkbutton", "radiobutton")):
            assert "background-image: none" not in body


def test_gtk3_override_css_keeps_nemo_desktop_transparent(
    sample_wallpapers: dict[str, Path],
) -> None:
    pal = extract_palette(sample_wallpapers["sunset_cyber"], accent_override="#3d7bff")
    css = _gtk3_override_css(pal)
    assert "window, .background {" not in css
    assert ":not(.nemo-desktop-window)" in css
    assert ".nemo-desktop-window" in css
    assert "background-color: transparent;" in css


def test_refresh_running_chromium_policies_only_when_lock_alive(
    isolated_paths: PigmintPaths,
    monkeypatch,
) -> None:
    helium_root = isolated_paths.config_dir.parent / "net.imput.helium"
    helium_root.mkdir(parents=True, exist_ok=True)
    lock_file = helium_root / "SingletonLock"
    lock_file.symlink_to(f"{socket.gethostname()}-{os.getpid()}")

    calls = []

    def fake_run(cmd, **kwargs):
        calls.append((cmd, kwargs))
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr("pigmint.targets.browsers.subprocess.run", fake_run)

    refreshed = _refresh_running_chromium_policies(isolated_paths)
    assert refreshed == [str(helium_root)]
    assert len(calls) == 1
    cmd, kwargs = calls[0]
    assert "--refresh-platform-policy" in cmd
    assert "--no-startup-window" in cmd
    assert kwargs.get("stdin") == subprocess.DEVNULL
    assert kwargs.get("stdout") == subprocess.DEVNULL
    assert kwargs.get("stderr") == subprocess.DEVNULL
    assert kwargs.get("timeout") == 5
    assert kwargs.get("check") is False

    # Closed browser (SingletonLock absent) must never be spawned.
    lock_file.unlink()
    calls.clear()
    assert _refresh_running_chromium_policies(isolated_paths) == []
    assert calls == []


def test_vscode_jsonc_preserves_comments_and_indent_on_insert_and_removal(
    sample_wallpapers: dict[str, Path],
    isolated_paths: PigmintPaths,
    fake_gsettings: FakeGSettingsClient,
    tmp_path: Path,
) -> None:
    xdg_config = isolated_paths.config_dir.parent
    code_user = xdg_config / "Code" / "User"
    code_user.mkdir(parents=True)
    orig_settings = (
        "{\n"
        "    // leading comment\n"
        '    "editor.tabSize": 4,\n'
        '    "files.autoSave": "afterDelay"\n'
        "}\n"
    )
    settings_path = code_user / "settings.json"
    settings_path.write_text(orig_settings, encoding="utf-8")

    engine = PigmintEngine(
        paths=isolated_paths,
        config=PigmintConfig(),
        gsettings=fake_gsettings,
        system_themes_dir=tmp_path / "no_themes",
        system_icons_dir=tmp_path / "no_icons",
    )
    rep = engine.apply(sample_wallpapers["sunset_cyber"], only_targets=("vscode",))
    assert rep.ok

    after_insert = settings_path.read_text(encoding="utf-8")
    assert "// leading comment" in after_insert
    assert '    "files.autoSave": "afterDelay",' in after_insert
    assert '    "workbench.colorTheme": "Pigmint"' in after_insert
    parsed = json.loads(_strip_jsonc(after_insert))
    assert parsed == {
        "editor.tabSize": 4,
        "files.autoSave": "afterDelay",
        "workbench.colorTheme": "Pigmint",
    }

    # Reset should remove only workbench.colorTheme while preserving comments & indentation
    engine.reset()
    after_reset = settings_path.read_text(encoding="utf-8")
    assert "// leading comment" in after_reset
    assert "workbench.colorTheme" not in after_reset
    assert after_reset == orig_settings


def test_load_theme_rejects_path_traversal_and_roundtrips_tint_and_saturation(
    sample_wallpapers: dict[str, Path],
    isolated_paths: PigmintPaths,
    fake_gsettings: FakeGSettingsClient,
    tmp_path: Path,
) -> None:
    import pytest

    engine = PigmintEngine(
        paths=isolated_paths,
        config=PigmintConfig(),
        gsettings=fake_gsettings,
        system_themes_dir=tmp_path / "no_themes",
        system_icons_dir=tmp_path / "no_icons",
    )

    for bad_name in ("../escape", "..\\escape", "foo/bar", "..", "."):
        with pytest.raises(ValueError):
            engine.load_theme(bad_name)

    rep1 = engine.apply(
        sample_wallpapers["sunset_cyber"],
        surface_tint=0.82,
        saturation=1.35,
        accent_override="#ff44aa",
        only_targets=("cinnamon_gtk",),
    )
    assert rep1.ok
    engine.save_theme("custom-saved")

    # Apply something completely different, then load saved theme
    engine.apply(
        sample_wallpapers["nordic_snow"],
        surface_tint=0.10,
        saturation=0.70,
        only_targets=("cinnamon_gtk",),
    )
    rep_loaded = engine.load_theme("custom-saved")
    assert rep_loaded.ok
    assert abs(rep_loaded.palette.surface_tint - 0.82) < 1e-6
    assert abs(rep_loaded.palette.saturation - 1.35) < 1e-6
    assert rep_loaded.palette.accent == "#ff44aa"


def test_save_and_load_theme_preserves_all_params_and_restores_wallpaper(
    sample_wallpapers: dict[str, Path],
    isolated_paths: PigmintPaths,
    fake_gsettings: FakeGSettingsClient,
    tmp_path: Path,
) -> None:
    import pytest

    engine = PigmintEngine(
        paths=isolated_paths,
        config=PigmintConfig(),
        gsettings=fake_gsettings,
        system_themes_dir=tmp_path / "no_themes",
        system_icons_dir=tmp_path / "no_icons",
    )

    sunset = sample_wallpapers["sunset_cyber"].resolve()
    nordic = sample_wallpapers["nordic_snow"].resolve()

    for theme_name, accent_override in (
        ("saved-no-override", None),
        ("saved-with-override", "#ff5588"),
    ):
        rep_orig = engine.apply(
            sunset,
            hue_shift=25.0,
            surface_tint=0.7,
            saturation=1.2,
            accent_override=accent_override,
            icon_base="Mint-X",
            only_targets=("wallpaper", "cinnamon_gtk"),
        )
        assert rep_orig.ok
        assert fake_gsettings.get("org.cinnamon.desktop.background", "picture-uri") == sunset.as_uri()

        # Simulate palette.json missing hue_shift/accent_override before save to verify state merge
        current_pal_file = isolated_paths.current_dir / "palette.json"
        current_pal_data = json.loads(current_pal_file.read_text(encoding="utf-8"))
        current_pal_data.pop("accent_override", None)
        current_pal_data.pop("hue_shift", None)
        current_pal_file.write_text(json.dumps(current_pal_data, indent=2) + "\n", encoding="utf-8")

        saved_dir = engine.save_theme(theme_name)
        saved_meta = json.loads((saved_dir / "palette.json").read_text(encoding="utf-8"))
        assert saved_meta["hue_shift"] == pytest.approx(25.0)
        assert saved_meta["accent_override"] == accent_override
        assert saved_meta["icon_base"] == "Mint-X"
        assert saved_meta["surface_tint"] == pytest.approx(0.7)
        assert saved_meta["saturation"] == pytest.approx(1.2)
        assert Path(saved_meta["wallpaper"]).resolve() == sunset

        # Switch to a different wallpaper and parameters
        rep_other = engine.apply(
            nordic,
            hue_shift=-40.0,
            surface_tint=0.15,
            saturation=0.8,
            accent_override="#00aaff" if accent_override is None else None,
            only_targets=("wallpaper", "cinnamon_gtk"),
        )
        assert rep_other.ok
        assert fake_gsettings.get("org.cinnamon.desktop.background", "picture-uri") == nordic.as_uri()

        # Loading the saved theme restores wallpaper and all palette parameters
        rep_loaded = engine.load_theme(theme_name)
        assert rep_loaded.ok
        assert fake_gsettings.get("org.cinnamon.desktop.background", "picture-uri") == sunset.as_uri()
        assert rep_loaded.palette.hue_shift == pytest.approx(25.0)
        assert rep_loaded.palette.surface_tint == pytest.approx(0.7)
        assert rep_loaded.palette.saturation == pytest.approx(1.2)
        assert rep_loaded.palette.accent == rep_orig.palette.accent

        loaded_state = load_state(isolated_paths)
        assert loaded_state["hue_shift"] == pytest.approx(25.0)
        assert loaded_state["surface_tint"] == pytest.approx(0.7)
        assert loaded_state["saturation"] == pytest.approx(1.2)
        assert loaded_state["accent_override"] == accent_override
        assert loaded_state["icon_base"] == "Mint-X"
        assert Path(loaded_state["wallpaper"]).resolve() == sunset


def test_gnome_terminal_stale_default_uuid_backup_and_restore(
    sample_wallpapers: dict[str, Path],
    isolated_paths: PigmintPaths,
    fake_gsettings: FakeGSettingsClient,
    tmp_path: Path,
) -> None:
    valid_uuid = "22222222-2222-2222-2222-222222222222"
    stale_uuid = "99999999-9999-9999-9999-999999999999"
    fake_gsettings.dconf_write("/org/gnome/terminal/legacy/profiles:/list", f"['{valid_uuid}']")
    fake_gsettings.dconf_write("/org/gnome/terminal/legacy/profiles:/default", f"'{stale_uuid}'")
    fake_gsettings.set("org.gnome.Terminal.ProfilesList", "list", f"['{valid_uuid}']")
    fake_gsettings.set("org.gnome.Terminal.ProfilesList", "default", stale_uuid)
    fake_gsettings.dconf_write(f"/org/gnome/terminal/legacy/profiles:/:{valid_uuid}/background-color", "'#101010'")

    engine = PigmintEngine(
        paths=isolated_paths,
        config=PigmintConfig(),
        gsettings=fake_gsettings,
        system_themes_dir=tmp_path / "no_themes",
        system_icons_dir=tmp_path / "no_icons",
    )
    rep = engine.apply(sample_wallpapers["sunset_cyber"], only_targets=("terminals",))
    assert rep.ok
    # Stale default falls back to uuids[0] and updates that profile
    assert fake_gsettings.dconf_read("/org/gnome/terminal/legacy/profiles:/default") == f"'{valid_uuid}'"
    assert fake_gsettings.dconf_read(f"/org/gnome/terminal/legacy/profiles:/:{valid_uuid}/background-color") != "'#101010'"

    reset_res = engine.reset()
    assert reset_res["restore_failures"] == []
    assert fake_gsettings.dconf_read("/org/gnome/terminal/legacy/profiles:/list") == f"['{valid_uuid}']"
    assert fake_gsettings.dconf_read("/org/gnome/terminal/legacy/profiles:/default") == f"'{stale_uuid}'"
    assert fake_gsettings.dconf_read(f"/org/gnome/terminal/legacy/profiles:/:{valid_uuid}/background-color") == "'#101010'"


def test_watcher_returns_exit_code_1_on_unexpected_gsettings_eof(
    isolated_paths: PigmintPaths,
    fake_gsettings: FakeGSettingsClient,
    monkeypatch,
    tmp_path: Path,
) -> None:
    engine = PigmintEngine(
        paths=isolated_paths,
        config=PigmintConfig(),
        gsettings=fake_gsettings,
        system_themes_dir=tmp_path / "no_themes",
        system_icons_dir=tmp_path / "no_icons",
    )
    watcher = WallpaperWatcher(engine, debounce_ms=50)

    class _FakeProc:
        def __init__(self) -> None:
            self.stdout = iter([])
            self._rc = 1

        def poll(self):
            return self._rc

        def terminate(self) -> None:
            pass

        def wait(self, timeout=None) -> int:
            return self._rc

        def kill(self) -> None:
            pass

    popen_kwargs = {}

    def fake_popen(cmd, **kwargs):
        popen_kwargs.update(kwargs)
        return _FakeProc()

    monkeypatch.setattr("pigmint.watcher.subprocess.Popen", fake_popen)

    previous_int = signal.getsignal(signal.SIGINT)
    previous_term = signal.getsignal(signal.SIGTERM)

    def sentinel_handler(_signum, _frame):
        return None

    signal.signal(signal.SIGINT, sentinel_handler)
    signal.signal(signal.SIGTERM, sentinel_handler)
    try:
        rc = watcher.run()
        assert rc == 1
        assert popen_kwargs.get("stderr") is None
        assert signal.getsignal(signal.SIGINT) is sentinel_handler
        assert signal.getsignal(signal.SIGTERM) is sentinel_handler
    finally:
        signal.signal(signal.SIGINT, previous_int)
        signal.signal(signal.SIGTERM, previous_term)


def test_gnome_terminal_uses_single_dconf_load_batch(
    sample_wallpapers: dict[str, Path],
    isolated_paths: PigmintPaths,
    fake_gsettings: FakeGSettingsClient,
    tmp_path: Path,
) -> None:
    uuid = "33333333-3333-3333-3333-333333333333"
    fake_gsettings.dconf_write("/org/gnome/terminal/legacy/profiles:/list", f"['{uuid}']")
    fake_gsettings.dconf_write("/org/gnome/terminal/legacy/profiles:/default", f"'{uuid}'")
    fake_gsettings.set("org.gnome.Terminal.ProfilesList", "list", f"['{uuid}']")
    fake_gsettings.set("org.gnome.Terminal.ProfilesList", "default", uuid)

    load_calls = []
    write_calls = []
    orig_load = fake_gsettings.dconf_load
    orig_write = fake_gsettings.dconf_write

    def spy_load(prefix: str, content: str) -> bool:
        load_calls.append((prefix, content))
        return orig_load(prefix, content)

    def spy_write(path: str, value: str) -> bool:
        write_calls.append((path, value))
        return orig_write(path, value)

    fake_gsettings.dconf_load = spy_load  # type: ignore[method-assign]
    fake_gsettings.dconf_write = spy_write  # type: ignore[method-assign]

    engine = PigmintEngine(
        paths=isolated_paths,
        config=PigmintConfig(),
        gsettings=fake_gsettings,
        system_themes_dir=tmp_path / "no_themes",
        system_icons_dir=tmp_path / "no_icons",
    )
    rep = engine.apply(sample_wallpapers["sunset_cyber"], only_targets=("terminals",))
    assert rep.ok
    assert len(load_calls) == 1
    assert load_calls[0][0] == f"/org/gnome/terminal/legacy/profiles:/:{uuid}/"
    assert write_calls == []
    assert fake_gsettings.dconf_read(f"/org/gnome/terminal/legacy/profiles:/:{uuid}/background-color") == f"'{rep.palette.background}'"
    assert fake_gsettings.dconf_read(f"/org/gnome/terminal/legacy/profiles:/:{uuid}/use-theme-colors") == "false"
    assert fake_gsettings.dconf_read(f"/org/gnome/terminal/legacy/profiles:/:{uuid}/palette") is not None


def test_kitty_and_alacritty_wiring_reload_and_cleanup(
    sample_wallpapers: dict[str, Path],
    isolated_paths: PigmintPaths,
    fake_gsettings: FakeGSettingsClient,
    monkeypatch,
    tmp_path: Path,
) -> None:
    xdg_config = isolated_paths.config_dir.parent

    kitty_dir = xdg_config / "kitty"
    kitty_dir.mkdir(parents=True)
    kitty_cfg = kitty_dir / "kitty.conf"
    kitty_cfg.write_text("font_size 12.0\n", encoding="utf-8")

    alacritty_dir = xdg_config / "alacritty"
    alacritty_dir.mkdir(parents=True)
    alacritty_cfg = alacritty_dir / "alacritty.toml"
    alacritty_cfg.write_text('[font]\nsize = 12.0\n\n[general]\nimport = ["~/.config/alacritty/fonts.toml"]\n', encoding="utf-8")

    pkill_calls = []

    def fake_run(cmd, **kwargs):
        pkill_calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr("pigmint.targets.terminals.subprocess.run", fake_run)
    monkeypatch.setattr("pigmint.targets.terminals.shutil.which", lambda name: "/usr/bin/pkill" if name == "pkill" else None)

    engine = PigmintEngine(
        paths=isolated_paths,
        config=PigmintConfig(),
        gsettings=fake_gsettings,
        system_themes_dir=tmp_path / "no_themes",
        system_icons_dir=tmp_path / "no_icons",
    )
    rep = engine.apply(sample_wallpapers["sunset_cyber"], only_targets=("terminals",))
    assert rep.ok

    assert (kitty_dir / "pigmint.conf").is_file()
    kitty_txt = kitty_cfg.read_text(encoding="utf-8")
    assert "font_size 12.0" in kitty_txt
    assert "include pigmint.conf" in kitty_txt
    assert "PIGMINT START" in kitty_txt
    assert any("-USR1" in cmd and "kitty" in cmd for cmd in pkill_calls)

    # Alacritty TOML stays valid and keeps existing imports without duplicate [general]
    assert (alacritty_dir / "pigmint.toml").is_file()
    alac_txt = alacritty_cfg.read_text(encoding="utf-8")
    assert alac_txt.count("[general]") == 1
    assert "~/.config/alacritty/fonts.toml" in alac_txt
    assert "pigmint.toml" in alac_txt

    # Reset cleans Kitty & Alacritty and reloads Kitty
    pkill_calls.clear()
    engine.reset()
    assert not (kitty_dir / "pigmint.conf").exists()
    assert kitty_cfg.read_text(encoding="utf-8") == "font_size 12.0\n"
    assert any("-USR1" in cmd and "kitty" in cmd for cmd in pkill_calls)
    assert not (alacritty_dir / "pigmint.toml").exists()
    alac_reset = alacritty_cfg.read_text(encoding="utf-8")
    assert "pigmint.toml" not in alac_reset
    assert "~/.config/alacritty/fonts.toml" in alac_reset


def test_btop_qtct_zed_obsidian_apply_and_reset(
    sample_wallpapers: dict[str, Path],
    isolated_paths: PigmintPaths,
    fake_gsettings: FakeGSettingsClient,
    monkeypatch,
    tmp_path: Path,
) -> None:
    xdg_config = isolated_paths.config_dir.parent

    # btop
    btop_dir = xdg_config / "btop"
    btop_dir.mkdir(parents=True)
    btop_conf = btop_dir / "btop.conf"
    orig_btop = '# btop config\ncolor_theme = "Default"\ntheme_background = True\n'
    btop_conf.write_text(orig_btop, encoding="utf-8")

    # qt5ct & qt6ct
    qt5_dir = xdg_config / "qt5ct"
    qt5_dir.mkdir(parents=True)
    qt5_conf = qt5_dir / "qt5ct.conf"
    orig_qt5 = (
        "[Appearance]\n"
        "custom_palette=false\n"
        "color_scheme_path=/usr/share/qt5ct/colors/darker.conf\n"
        "style=Fusion\n"
        "\n"
        "[Fonts]\n"
        "general=Sans\n"
    )
    qt5_conf.write_text(orig_qt5, encoding="utf-8")

    # Zed with JSONC comment & existing theme
    zed_dir = xdg_config / "zed"
    zed_dir.mkdir(parents=True)
    zed_settings = zed_dir / "settings.json"
    orig_zed = (
        "{\n"
        "  // keep Zed comment\n"
        '  "buffer_font_size": 14,\n'
        '  "theme": "One Dark"\n'
        "}\n"
    )
    zed_settings.write_text(orig_zed, encoding="utf-8")

    # Obsidian vault
    vault_dir = isolated_paths.home / "Notes" / "MyVault"
    (vault_dir / ".obsidian").mkdir(parents=True)
    obs_cfg_dir = xdg_config / "obsidian"
    obs_cfg_dir.mkdir(parents=True)
    (obs_cfg_dir / "obsidian.json").write_text(
        json.dumps({"vaults": {"abc123": {"path": str(vault_dir), "ts": 12345}}}),
        encoding="utf-8",
    )

    pkill_calls = []

    def fake_run(cmd, **kwargs):
        pkill_calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr("pigmint.targets.apps.subprocess.run", fake_run)
    monkeypatch.setattr("pigmint.targets.apps.shutil.which", lambda name: "/usr/bin/pkill" if name == "pkill" else None)

    engine = PigmintEngine(
        paths=isolated_paths,
        config=PigmintConfig(),
        gsettings=fake_gsettings,
        system_themes_dir=tmp_path / "no_themes",
        system_icons_dir=tmp_path / "no_icons",
    )
    rep = engine.apply(sample_wallpapers["sunset_cyber"], only_targets=("apps",))
    assert rep.ok

    # btop assertions
    btop_theme = btop_dir / "themes" / "pigmint.theme"
    assert btop_theme.is_file()
    assert f'color_theme = "{btop_theme}"' in btop_conf.read_text(encoding="utf-8")
    assert "theme_background = True" in btop_conf.read_text(encoding="utf-8")
    assert any("-USR2" in cmd and "btop" in cmd for cmd in pkill_calls)

    # qt5ct assertions
    qt5_theme = qt5_dir / "colors" / "pigmint.conf"
    assert qt5_theme.is_file()
    qt5_after = qt5_conf.read_text(encoding="utf-8")
    assert "custom_palette=true" in qt5_after
    assert f"color_scheme_path={qt5_theme}" in qt5_after
    assert "style=Fusion" in qt5_after
    assert "[Fonts]\ngeneral=Sans\n" in qt5_after

    # Zed assertions
    zed_theme_path = zed_dir / "themes" / "pigmint.json"
    assert zed_theme_path.is_file()
    zed_theme_json = json.loads(zed_theme_path.read_text(encoding="utf-8"))
    assert zed_theme_json["$schema"] == "https://zed.dev/schema/themes/v0.2.0.json"
    assert zed_theme_json["themes"][0]["name"] == "Pigmint"
    assert zed_theme_json["themes"][0]["appearance"] == rep.palette.mode
    assert zed_theme_json["themes"][0]["style"]["background"] == rep.palette.background
    zed_after = zed_settings.read_text(encoding="utf-8")
    assert "// keep Zed comment" in zed_after
    assert '"theme": "Pigmint"' in zed_after

    # Obsidian assertions
    obs_snippet = vault_dir / ".obsidian" / "snippets" / "pigmint.css"
    assert obs_snippet.is_file()
    obs_css = obs_snippet.read_text(encoding="utf-8")
    assert f"--background-primary: {rep.palette.background};" in obs_css
    assert f"--interactive-accent: {rep.palette.accent};" in obs_css
    assert "--text-on-accent:" in obs_css

    # Reset restores all configs and removes generated files
    pkill_calls.clear()
    engine.reset()
    assert btop_conf.read_text(encoding="utf-8") == orig_btop
    assert not btop_theme.exists()
    assert any("-USR2" in cmd and "btop" in cmd for cmd in pkill_calls)
    assert qt5_conf.read_text(encoding="utf-8") == orig_qt5
    assert not qt5_theme.exists()
    assert zed_settings.read_text(encoding="utf-8") == orig_zed
    assert not zed_theme_path.exists()
    assert not obs_snippet.exists()


def test_import_omarchy_folder_with_background(
    sample_wallpapers: dict[str, Path],
    isolated_paths: PigmintPaths,
    fake_gsettings: FakeGSettingsClient,
    tmp_path: Path,
) -> None:
    omarchy_dir = tmp_path / "omarchy-tokyo"
    bg_dir = omarchy_dir / "backgrounds"
    bg_dir.mkdir(parents=True)
    wp_copy = bg_dir / "wp.png"
    wp_copy.write_bytes(sample_wallpapers["sunset_cyber"].read_bytes())

    (omarchy_dir / "colors.toml").write_text(
        'accent = "#7aa2f7"\n'
        'background = "#1a1b26"\n'
        'foreground = "#c0caf5"\n',
        encoding="utf-8",
    )

    engine = PigmintEngine(
        paths=isolated_paths,
        config=PigmintConfig(),
        gsettings=fake_gsettings,
        system_themes_dir=tmp_path / "no_themes",
        system_icons_dir=tmp_path / "no_icons",
    )
    rep = engine.import_omarchy(omarchy_dir)
    assert rep.ok
    assert Path(rep.palette.wallpaper).resolve() == wp_copy.resolve()
    assert rep.palette.accent == "#7aa2f7"
    assert fake_gsettings.get("org.cinnamon.desktop.background", "picture-uri") == wp_copy.resolve().as_uri()


def test_cycle_wallpaper_and_delete_theme(
    sample_wallpapers: dict[str, Path],
    isolated_paths: PigmintPaths,
    fake_gsettings: FakeGSettingsClient,
    monkeypatch,
    tmp_path: Path,
) -> None:
    import pytest

    empty_sys_bg = tmp_path / "empty_sys_bg"
    empty_sys_bg.mkdir()
    monkeypatch.setattr("pigmint.engine._SYSTEM_BACKGROUNDS_DIR", empty_sys_bg)

    wp_dir = isolated_paths.home / "Pictures" / "Wallpapers"
    wp_dir.mkdir(parents=True)
    wp_a = wp_dir / "01_a.png"
    wp_b = wp_dir / "02_b.png"
    wp_c = wp_dir / "03_c.png"
    wp_a.write_bytes(sample_wallpapers["sunset_cyber"].read_bytes())
    wp_b.write_bytes(sample_wallpapers["ocean_forest"].read_bytes())
    wp_c.write_bytes(sample_wallpapers["nordic_snow"].read_bytes())

    engine = PigmintEngine(
        paths=isolated_paths,
        config=PigmintConfig(),
        gsettings=fake_gsettings,
        system_themes_dir=tmp_path / "no_themes",
        system_icons_dir=tmp_path / "no_icons",
    )

    # Sequential cycling wraps around cleanly
    r1 = engine.cycle_wallpaper()
    assert r1.ok and Path(r1.palette.wallpaper) == wp_a.resolve()
    r2 = engine.cycle_wallpaper()
    assert r2.ok and Path(r2.palette.wallpaper) == wp_b.resolve()
    r3 = engine.cycle_wallpaper()
    assert r3.ok and Path(r3.palette.wallpaper) == wp_c.resolve()
    r4 = engine.cycle_wallpaper()
    assert r4.ok and Path(r4.palette.wallpaper) == wp_a.resolve()

    # Random cycling picks a wallpaper different from current
    r_rand = engine.cycle_wallpaper(random_pick=True)
    assert r_rand.ok
    assert Path(r_rand.palette.wallpaper) != wp_a.resolve()

    # delete_theme rejects traversal and removes valid saved themes
    engine.save_theme("temp-theme")
    assert "temp-theme" in engine.list_saved_themes()
    for bad in ("../outside", "a/b", "a\\b", "..", "."):
        with pytest.raises(ValueError):
            engine.delete_theme(bad)
    assert engine.delete_theme("temp-theme") is True
    assert engine.delete_theme("temp-theme") is False
    assert "temp-theme" not in engine.list_saved_themes()


def test_quantized_png_recoloring_preserves_exact_alpha_and_shifts_green(
    sample_wallpapers: dict[str, Path],
    tmp_path: Path,
) -> None:
    pal = extract_palette(sample_wallpapers["sunset_cyber"], accent_override="#3d7bff")

    src = tmp_path / "mint_widget.png"
    img = Image.new("RGBA", (8, 4), (0, 0, 0, 0))
    # Row 0: Mint-Y green with varying exact alpha values (0, 64, 128, 255)
    img.putpixel((0, 0), (53, 168, 84, 0))
    img.putpixel((1, 0), (53, 168, 84, 64))
    img.putpixel((2, 0), (53, 168, 84, 128))
    img.putpixel((3, 0), (53, 168, 84, 255))
    # Row 1: Mint-Y folder green with varying exact alpha values
    img.putpixel((0, 1), (110, 178, 92, 0))
    img.putpixel((1, 1), (110, 178, 92, 95))
    img.putpixel((2, 1), (110, 178, 92, 180))
    img.putpixel((3, 1), (110, 178, 92, 255))
    # Row 2: Semantic red & pure gray with semi-transparent alpha
    img.putpixel((0, 2), (220, 40, 40, 173))
    img.putpixel((1, 2), (120, 120, 120, 210))
    img.save(src, format="PNG")

    dst_theme = tmp_path / "theme_out.png"
    remap_png_accent(src, dst_theme, pal, {})
    with Image.open(dst_theme) as out_t:
        out_t_rgba = out_t.convert("RGBA")
        # Exact alpha preserved for every pixel
        for y in range(4):
            for x in range(8):
                assert out_t_rgba.getpixel((x, y))[3] == img.getpixel((x, y))[3]
        # Green shifted away from Mint green
        assert out_t_rgba.getpixel((1, 0))[:3] != (53, 168, 84)
        assert out_t_rgba.getpixel((2, 0))[:3] != (53, 168, 84)
        assert out_t_rgba.getpixel((3, 0))[:3] != (53, 168, 84)
        # Semantic red preserved
        assert out_t_rgba.getpixel((0, 2)) == (220, 40, 40, 173)

    dst_icon = tmp_path / "icon_out.png"
    _recolor_folder_png(src, dst_icon, pal, {})
    with Image.open(dst_icon) as out_i:
        out_i_rgba = out_i.convert("RGBA")
        # Exact alpha preserved for every pixel
        for y in range(4):
            for x in range(8):
                assert out_i_rgba.getpixel((x, y))[3] == img.getpixel((x, y))[3]
        # Mint-Y folder green shifted away
        assert out_i_rgba.getpixel((1, 1))[:3] != (110, 178, 92)
        assert out_i_rgba.getpixel((2, 1))[:3] != (110, 178, 92)
        assert out_i_rgba.getpixel((3, 1))[:3] != (110, 178, 92)
        # Semantic red and pure gray preserved untouched
        assert out_i_rgba.getpixel((0, 2)) == (220, 40, 40, 173)
        assert out_i_rgba.getpixel((1, 2)) == (120, 120, 120, 210)


def test_theme_and_icon_disk_cache_hit_and_hardlinks(
    sample_wallpapers: dict[str, Path],
    isolated_paths: PigmintPaths,
    fake_gsettings: FakeGSettingsClient,
    synthetic_mint_themes: Path,
    synthetic_mint_icons: Path,
) -> None:
    cache_root = getattr(isolated_paths, "cache_dir", None) or (isolated_paths.home / ".cache" / "pigmint")
    engine = PigmintEngine(
        paths=isolated_paths,
        config=PigmintConfig(),
        gsettings=fake_gsettings,
        system_themes_dir=synthetic_mint_themes,
        system_icons_dir=synthetic_mint_icons,
    )

    rep1 = engine.apply(
        sample_wallpapers["sunset_cyber"],
        accent_override="#3d7bff",
        only_targets=("cinnamon_gtk", "icons"),
    )
    assert rep1.ok
    assert rep1.theme_name == "Pigmint-1"
    assert rep1.icon_theme_name == "Pigmint-Icons-1"

    theme_cache_entries = [p for p in (cache_root / "themes").iterdir() if p.is_dir() and not p.name.startswith(".")]
    icon_cache_entries = [p for p in (cache_root / "icons").iterdir() if p.is_dir() and not p.name.startswith(".")]
    assert len(theme_cache_entries) == 1
    assert len(icon_cache_entries) == 1
    # index.theme and icon-theme.cache must be excluded from cached template dirs
    assert not (theme_cache_entries[0] / "index.theme").exists()
    assert not (icon_cache_entries[0] / "index.theme").exists()
    assert not (icon_cache_entries[0] / "icon-theme.cache").exists()

    # Second apply with identical palette -> cache hit, new generation names in index.theme
    rep2 = engine.apply(
        sample_wallpapers["sunset_cyber"],
        accent_override="#3d7bff",
        only_targets=("cinnamon_gtk", "icons"),
    )
    assert rep2.ok
    assert rep2.theme_name == "Pigmint-2"
    assert rep2.icon_theme_name == "Pigmint-Icons-2"

    # Still exactly 1 cached entry each
    assert len([p for p in (cache_root / "themes").iterdir() if p.is_dir() and not p.name.startswith(".")]) == 1
    assert len([p for p in (cache_root / "icons").iterdir() if p.is_dir() and not p.name.startswith(".")]) == 1

    # Fresh index.theme files must reflect generation 2 names
    theme_idx = (isolated_paths.themes_dir / "Pigmint-2" / "index.theme").read_text(encoding="utf-8")
    icon_idx = (isolated_paths.icons_dir / "Pigmint-Icons-2" / "index.theme").read_text(encoding="utf-8")
    assert "Name=Pigmint-2" in theme_idx
    assert "GtkTheme=Pigmint-2" in theme_idx
    assert "IconTheme=Pigmint-Icons-2" in theme_idx
    assert "Name=Pigmint-Icons-2" in icon_idx

    # Hardlinked materialization shares inode with cached template files
    cached_css = theme_cache_entries[0] / "cinnamon" / "cinnamon.css"
    live_css = isolated_paths.themes_dir / "Pigmint-2" / "cinnamon" / "cinnamon.css"
    assert cached_css.stat().st_ino == live_css.stat().st_ino

    cached_icon = icon_cache_entries[0] / "places" / "48" / "folder.png"
    live_icon = isolated_paths.icons_dir / "Pigmint-Icons-2" / "places" / "48" / "folder.png"
    assert cached_icon.stat().st_ino == live_icon.stat().st_ino
    assert (isolated_paths.icons_dir / "Pigmint-Icons-2" / "places" / "48" / "inode-directory.png").is_symlink()


def test_theme_and_icon_cache_lru_eviction_caps_at_eight(
    sample_wallpapers: dict[str, Path],
    isolated_paths: PigmintPaths,
    fake_gsettings: FakeGSettingsClient,
    synthetic_mint_themes: Path,
    synthetic_mint_icons: Path,
) -> None:
    cache_root = getattr(isolated_paths, "cache_dir", None) or (isolated_paths.home / ".cache" / "pigmint")
    engine = PigmintEngine(
        paths=isolated_paths,
        config=PigmintConfig(),
        gsettings=fake_gsettings,
        system_themes_dir=synthetic_mint_themes,
        system_icons_dir=synthetic_mint_icons,
    )

    accents = [
        "#e04f5f",
        "#e67e22",
        "#f1c40f",
        "#2ecc71",
        "#1abc9c",
        "#3498db",
        "#5b6cf9",
        "#9b59b6",
        "#ff4fa3",
        "#00bcd4",
    ]
    for acc in accents:
        rep = engine.apply(
            sample_wallpapers["sunset_cyber"],
            accent_override=acc,
            only_targets=("cinnamon_gtk", "icons"),
        )
        assert rep.ok

    theme_entries = [p for p in (cache_root / "themes").iterdir() if p.is_dir() and not p.name.startswith(".")]
    icon_entries = [p for p in (cache_root / "icons").iterdir() if p.is_dir() and not p.name.startswith(".")]
    assert len(theme_entries) <= 8
    assert len(icon_entries) <= 8


def test_discover_icon_bases_collapses_mint_variants_and_orders_families(
    tmp_path: Path,
) -> None:
    sys_icons = tmp_path / "sys_icons"
    home = tmp_path / "home"
    user_icons = home / ".icons"
    local_icons = home / ".local" / "share" / "icons"

    for base_root, theme_names in (
        (
            sys_icons,
            (
                "Mint-Y",
                "Mint-Y-Red",
                "Mint-L",
                "Mint-L-Aqua",
                "Mint-X",
                "Mint-X-Blue",
                "Adwaita",
                "hicolor",
                "default",
                "LoginIcons",
                "ubuntu-mono-dark",
                "Pigmint-Icons-1",
            ),
        ),
        (user_icons, ("Papirus-Dark", "Pigmint-Icons-2")),
        (local_icons, ("Papirus", "Mint-Y-Purple")),
    ):
        for name in theme_names:
            (base_root / name / "places" / "48").mkdir(parents=True)

    # Theme without places/ directory must be ignored
    (sys_icons / "CursorOnly" / "cursors").mkdir(parents=True)

    found = discover_icon_bases(system_icons_dir=sys_icons, home=home)
    assert found == ["Mint-Y", "Mint-L", "Mint-X", "Adwaita", "Papirus", "Papirus-Dark"]

    # If a Mint color variant exists WITHOUT its canonical base family, keep it
    solo_sys = tmp_path / "solo_sys_icons"
    (solo_sys / "Mint-L-Teal" / "places" / "48").mkdir(parents=True)
    assert discover_icon_bases(system_icons_dir=solo_sys, home=None) == ["Mint-L-Teal"]


def test_mint_x_png_and_svg_recoloring_guards_ids_and_normalizes_variant(
    sample_wallpapers: dict[str, Path],
    isolated_paths: PigmintPaths,
    fake_gsettings: FakeGSettingsClient,
    tmp_path: Path,
) -> None:
    sys_icons = tmp_path / "sys_icons"
    for rel in ("places/16", "places/48", "places/scalable", "places/symbolic"):
        (sys_icons / "Mint-X" / rel).mkdir(parents=True)
    (sys_icons / "Mint-X-Aqua" / "places" / "48").mkdir(parents=True)

    # PNG folder icon (Mint green)
    png_48 = Image.new("RGBA", (48, 48), (110, 178, 92, 255))
    png_48.save(sys_icons / "Mint-X" / "places" / "48" / "folder.png")

    # SVG folder icon with id=, href=, url() guards plus fill=, #RGB, and rgba()
    svg_content = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">\n'
        '  <defs><linearGradient id="#6eb25c"/></defs>\n'
        '  <use href="#6eb25c"/>\n'
        '  <rect fill="#6eb25c" mask="url(#6eb25c)" width="40" height="30"/>\n'
        '  <path style="fill:rgba(110, 178, 92, 0.75);stroke:#6b5" d="M0 0h10v10z"/>\n'
        '  <circle fill="#e82127" cx="5" cy="5" r="2"/>\n'
        "</svg>\n"
    )
    (sys_icons / "Mint-X" / "places" / "scalable" / "folder.svg").write_text(svg_content, encoding="utf-8")

    # Symbolic SVGs must NOT be recolored
    sym_svg = '<svg><path fill="#6eb25c" d="M0 0h8v8z"/></svg>\n'
    (sys_icons / "Mint-X" / "places" / "symbolic" / "folder.svg").write_text(sym_svg, encoding="utf-8")
    (sys_icons / "Mint-X" / "places" / "16" / "folder-symbolic.svg").write_text(sym_svg, encoding="utf-8")

    # Live gsettings points to Mint-X-Aqua -> must auto-normalize to Mint-X
    fake_gsettings.set("org.cinnamon.desktop.interface", "icon-theme", "Mint-X-Aqua")

    engine = PigmintEngine(
        paths=isolated_paths,
        config=PigmintConfig(),
        gsettings=fake_gsettings,
        system_themes_dir=tmp_path / "no_themes",
        system_icons_dir=sys_icons,
    )
    rep = engine.apply(
        sample_wallpapers["sunset_cyber"],
        accent_override="#3d7bff",
        only_targets=("icons",),
    )
    assert rep.ok
    icon_res = next(r for r in rep.results if r.name == "icons")
    assert "from Mint-X" in icon_res.message

    out_dir = isolated_paths.icons_dir / rep.icon_theme_name
    index_txt = (out_dir / "index.theme").read_text(encoding="utf-8")
    assert "Inherits=Mint-X,Adwaita,gnome,hicolor" in index_txt

    with Image.open(out_dir / "places" / "48" / "folder.png") as im:
        assert im.getpixel((0, 0))[:3] != (110, 178, 92)

    svg_out = (out_dir / "places" / "scalable" / "folder.svg").read_text(encoding="utf-8")
    assert 'id="#6eb25c"' in svg_out
    assert 'href="#6eb25c"' in svg_out
    assert "url(#6eb25c)" in svg_out
    assert 'fill="#6eb25c"' not in svg_out
    assert "rgba(110, 178, 92, 0.75)" not in svg_out
    assert ", 0.75)" in svg_out
    assert 'fill="#e82127"' in svg_out  # semantic red preserved

    # Symbolic files untouched
    assert (out_dir / "places" / "symbolic" / "folder.svg").read_text(encoding="utf-8") == sym_svg
    assert (out_dir / "places" / "16" / "folder-symbolic.svg").read_text(encoding="utf-8") == sym_svg


def test_mint_l_and_mint_l_blue_auto_detection(
    sample_wallpapers: dict[str, Path],
    isolated_paths: PigmintPaths,
    fake_gsettings: FakeGSettingsClient,
    tmp_path: Path,
) -> None:
    sys_icons = tmp_path / "sys_icons"
    for name in ("Mint-Y", "Mint-L", "Mint-L-Blue"):
        p = sys_icons / name / "places" / "48"
        p.mkdir(parents=True)
        Image.new("RGBA", (48, 48), (110, 178, 92, 255)).save(p / "folder.png")

    fake_gsettings.set("org.cinnamon.desktop.interface", "icon-theme", "Mint-L-Blue")

    engine = PigmintEngine(
        paths=isolated_paths,
        config=PigmintConfig(),
        gsettings=fake_gsettings,
        system_themes_dir=tmp_path / "no_themes",
        system_icons_dir=sys_icons,
    )
    rep = engine.apply(sample_wallpapers["sunset_cyber"], only_targets=("icons",))
    assert rep.ok
    assert "from Mint-L" in next(r for r in rep.results if r.name == "icons").message
    idx = (isolated_paths.icons_dir / rep.icon_theme_name / "index.theme").read_text(encoding="utf-8")
    assert "Inherits=Mint-L,Mint-Y,Adwaita,gnome,hicolor" in idx

    # Explicit override with Mint-L also works without mutating engine.config
    rep2 = engine.apply(sample_wallpapers["sunset_cyber"], only_targets=("icons",), icon_base="Mint-L")
    assert rep2.ok
    assert engine.config.icon_base == "auto"
    assert "from Mint-L" in next(r for r in rep2.results if r.name == "icons").message


def test_non_mint_blue_theme_auto_detects_hue_and_avoids_cache_collision(
    sample_wallpapers: dict[str, Path],
    isolated_paths: PigmintPaths,
    fake_gsettings: FakeGSettingsClient,
    tmp_path: Path,
) -> None:
    sys_icons = tmp_path / "sys_icons"
    # Synthetic Papirus with blue #4a88d8 folder PNG and SVG
    for rel in ("places/48", "places/scalable"):
        (sys_icons / "Papirus" / rel).mkdir(parents=True)
    blue_rgb = hex_to_rgb("#4a88d8")
    Image.new("RGBA", (48, 48), (*blue_rgb, 255)).save(sys_icons / "Papirus" / "places" / "48" / "folder.png")
    (sys_icons / "Papirus" / "places" / "scalable" / "folder.svg").write_text(
        '<svg><rect fill="#4a88d8" width="48" height="36"/><rect fill="#e82127" width="4" height="4"/></svg>\n',
        encoding="utf-8",
    )

    # Also add Mint-X so we can verify switching bases never collides in disk cache
    (sys_icons / "Mint-X" / "places" / "48").mkdir(parents=True)
    Image.new("RGBA", (48, 48), (110, 178, 92, 255)).save(sys_icons / "Mint-X" / "places" / "48" / "folder.png")

    engine = PigmintEngine(
        paths=isolated_paths,
        config=PigmintConfig(),
        gsettings=fake_gsettings,
        system_themes_dir=tmp_path / "no_themes",
        system_icons_dir=sys_icons,
    )

    rep_pap = engine.apply(
        sample_wallpapers["sunset_cyber"],
        accent_override="#ff6633",
        only_targets=("icons",),
        icon_base="Papirus",
    )
    assert rep_pap.ok
    assert "from Papirus" in next(r for r in rep_pap.results if r.name == "icons").message
    out_pap = isolated_paths.icons_dir / rep_pap.icon_theme_name
    assert "Inherits=Papirus,Mint-Y,Adwaita,gnome,hicolor" in (out_pap / "index.theme").read_text(encoding="utf-8")

    with Image.open(out_pap / "places" / "48" / "folder.png") as im:
        px = im.getpixel((0, 0))[:3]
        assert px != blue_rgb
    svg_pap = (out_pap / "places" / "scalable" / "folder.svg").read_text(encoding="utf-8")
    assert 'fill="#4a88d8"' not in svg_pap
    assert 'fill="#e82127"' in svg_pap

    # Switch to Mint-X with identical palette -> must produce a distinct cache entry
    rep_mx = engine.apply(
        sample_wallpapers["sunset_cyber"],
        accent_override="#ff6633",
        only_targets=("icons",),
        icon_base="Mint-X",
    )
    assert rep_mx.ok
    out_mx = isolated_paths.icons_dir / rep_mx.icon_theme_name
    assert "Inherits=Mint-X,Adwaita,gnome,hicolor" in (out_mx / "index.theme").read_text(encoding="utf-8")

    cache_root = getattr(isolated_paths, "cache_dir", None) or (isolated_paths.home / ".cache" / "pigmint")
    icon_cache_entries = [p for p in (cache_root / "icons").iterdir() if p.is_dir() and not p.name.startswith(".")]
    assert len(icon_cache_entries) == 2

    # Verify hue wraparound helper around 0/360 degrees
    assert _hue_in_band(5.0, (340.0, 64.0)) is True
    assert _hue_in_band(350.0, (340.0, 64.0)) is True
    assert _hue_in_band(180.0, (340.0, 64.0)) is False


def test_config_icon_base_persistence_and_svg_helper(
    sample_wallpapers: dict[str, Path],
    tmp_path: Path,
) -> None:
    cfg_path = tmp_path / "config.toml"
    cfg = PigmintConfig(icon_base="  Mint-X  ")
    cfg.save(cfg_path)
    loaded = PigmintConfig.load(cfg_path)
    assert loaded.icon_base == "Mint-X"

    # Empty / whitespace defaults back to "auto"
    cfg_path.write_text('mode = "dark"\nicon_base = "   "\n', encoding="utf-8")
    assert PigmintConfig.load(cfg_path).icon_base == "auto"

    # [theme] table fallback supported on load
    cfg_path.write_text('[theme]\nicon_base = "Papirus"\n', encoding="utf-8")
    assert PigmintConfig.load(cfg_path).icon_base == "Papirus"

    # Direct _recolor_folder_svg check with rgb() token
    pal = extract_palette(sample_wallpapers["sunset_cyber"], accent_override="#ff6633")
    src_svg = tmp_path / "in.svg"
    dst_svg = tmp_path / "out.svg"
    src_svg.write_text('<svg><rect fill="rgb(110, 178, 92)" id="#6eb25c"/></svg>\n', encoding="utf-8")
    _recolor_folder_svg(src_svg, dst_svg, pal, (98.0, 185.0), 0.68, {}, None)
    result = dst_svg.read_text(encoding="utf-8")
    assert "rgb(110, 178, 92)" not in result
    assert 'id="#6eb25c"' in result


def test_humanity_svg_directories_are_scalable_and_recolor_full_orange_gradient(
    sample_wallpapers: dict[str, Path],
    isolated_paths: PigmintPaths,
    fake_gsettings: FakeGSettingsClient,
    tmp_path: Path,
) -> None:
    sys_icons = tmp_path / "sys_icons"
    humanity = sys_icons / "Humanity"
    for rel in ("places/48", "places/48@2x", "places/64", "places/128"):
        (humanity / rel).mkdir(parents=True)
    (humanity / "index.theme").write_text(
        "[Icon Theme]\nName=Humanity\nInherits=Adwaita,hicolor\nDirectories=places/48,places/48@2x,places/64,places/128\n",
        encoding="utf-8",
    )

    folder_svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">\n'
        '  <defs>\n'
        '    <linearGradient id="folderGrad">\n'
        '      <stop offset="0" style="stop-color:#fce94f"/>\n'
        '      <stop offset="1" style="stop-color:#ce5c00"/>\n'
        '    </linearGradient>\n'
        '  </defs>\n'
        '  <path style="fill:#e9b96e;stop-color:#ce5c00;stroke:#8f5902" d="M4 12h56v40H4z"/>\n'
        '  <rect fill="rgb(96%, 47%, 0%)" width="20" height="10"/>\n'
        '  <circle fill="#3465a4" cx="10" cy="10" r="2"/>\n'
        '</svg>\n'
    )
    (humanity / "places" / "48" / "folder.svg").write_text(folder_svg, encoding="utf-8")
    (humanity / "places" / "48" / "inode-directory.svg").symlink_to("folder.svg")
    (humanity / "places" / "48@2x" / "folder.svg").write_text(folder_svg, encoding="utf-8")
    (humanity / "places" / "64" / "folder.svg").write_text(folder_svg, encoding="utf-8")
    # Pure-PNG size dir should remain Type=Fixed
    Image.new("RGBA", (128, 128), (206, 92, 0, 255)).save(humanity / "places" / "128" / "folder.png")

    engine = PigmintEngine(
        paths=isolated_paths,
        config=PigmintConfig(),
        gsettings=fake_gsettings,
        system_themes_dir=tmp_path / "no_themes",
        system_icons_dir=sys_icons,
    )
    rep = engine.apply(
        sample_wallpapers["sunset_cyber"],
        accent_override="#3d7bff",
        only_targets=("icons",),
        icon_base="Humanity",
    )
    assert rep.ok

    out_dir = isolated_paths.icons_dir / rep.icon_theme_name
    index_txt = (out_dir / "index.theme").read_text(encoding="utf-8")

    # Parse INI sections manually to verify exact per-directory keys
    sections: Dict[str, Dict[str, str]] = {}
    current = ""
    for line in index_txt.splitlines():
        s = line.strip()
        if s.startswith("[") and s.endswith("]"):
            current = s[1:-1]
            sections[current] = {}
        elif "=" in s and current:
            k, v = s.split("=", 1)
            sections[current][k.strip()] = v.strip()

    for scalable_dir in ("places/48", "places/64"):
        assert sections[scalable_dir]["Type"] == "Scalable"
        assert sections[scalable_dir]["MinSize"] == "8"
        assert sections[scalable_dir]["MaxSize"] == "512"
        assert sections[scalable_dir]["Context"] == "Places"
        assert "Scale" not in sections[scalable_dir]

    assert sections["places/48@2x"]["Type"] == "Scalable"
    assert sections["places/48@2x"]["Scale"] == "2"
    assert sections["places/48@2x"]["MinSize"] == "8"
    assert sections["places/48@2x"]["MaxSize"] == "512"
    assert sections["places/128"]["Type"] == "Fixed"

    # All orange/amber/brown/yellow stops must be recolored away from original values
    for rel in ("places/48/folder.svg", "places/64/folder.svg"):
        out_svg = (out_dir / rel).read_text(encoding="utf-8")
        for orig_hex in ("#e9b96e", "#ce5c00", "#8f5902", "#fce94f"):
            assert orig_hex not in out_svg.lower(), f"{orig_hex} remained in {rel}: {out_svg}"
        assert "rgb(96%, 47%, 0%)" not in out_svg
        assert "#3465a4" in out_svg  # unrelated blue preserved

    # Pure sibling symlink preserved
    sib = out_dir / "places" / "48" / "inode-directory.svg"
    assert sib.is_symlink()
    assert os.readlink(sib) == "folder.svg"


def test_humanity_dark_merges_inherited_places_and_dereferences_external_symlinks(
    sample_wallpapers: dict[str, Path],
    isolated_paths: PigmintPaths,
    fake_gsettings: FakeGSettingsClient,
    tmp_path: Path,
) -> None:
    sys_icons = tmp_path / "sys_icons"
    for generic in ("Adwaita", "hicolor", "Mint-Y"):
        (sys_icons / generic / "places" / "48").mkdir(parents=True)
        (sys_icons / generic / "places" / "48" / "should-not-merge.svg").write_text("<svg/>", encoding="utf-8")

    humanity = sys_icons / "Humanity"
    (humanity / "places" / "48").mkdir(parents=True)
    (humanity / "index.theme").write_text(
        "[Icon Theme]\nName=Humanity\nInherits=Adwaita,Mint-Y,hicolor\n",
        encoding="utf-8",
    )
    parent_svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 48 48">\n'
        '  <path style="fill:#e9b96e;stop-color:#ce5c00;stroke:#8f5902" d="M2 8h44v32H2z"/>\n'
        '</svg>\n'
    )
    (humanity / "places" / "48" / "folder.svg").write_text(parent_svg, encoding="utf-8")

    humanity_dark = sys_icons / "Humanity-Dark"
    (humanity_dark / "places" / "16").mkdir(parents=True)
    (humanity_dark / "places" / "22").mkdir(parents=True)
    (humanity_dark / "index.theme").write_text(
        "[Icon Theme]\nName=Humanity-Dark\nInherits=Humanity,hicolor\n",
        encoding="utf-8",
    )
    (humanity_dark / "places" / "16" / "folder.svg").write_text(
        '<svg xmlns="http://www.w3.org/2000/svg"><rect fill="#ce5c00" width="16" height="12"/></svg>\n',
        encoding="utf-8",
    )
    # External symlink pointing outside size_dir to parent theme's 48px folder.svg
    (humanity_dark / "places" / "22" / "folder.svg").symlink_to("../../../Humanity/places/48/folder.svg")

    assert _ICON_CACHE_VERSION == "v4"
    assert _read_theme_inherits(humanity_dark) == ["Humanity", "hicolor"]
    merged_dirs = _collect_inherited_places_dirs("Humanity-Dark", [sys_icons])
    assert merged_dirs == [humanity / "places", humanity_dark / "places"]

    # Cache key must change if the merged dir list differs
    pal = extract_palette(sample_wallpapers["sunset_cyber"], accent_override="#3d7bff")
    key_single = _icon_cache_key("Humanity-Dark", [humanity_dark / "places"], 100, pal)
    key_merged = _icon_cache_key("Humanity-Dark", merged_dirs, 100, pal)
    assert key_single != key_merged

    engine = PigmintEngine(
        paths=isolated_paths,
        config=PigmintConfig(),
        gsettings=fake_gsettings,
        system_themes_dir=tmp_path / "no_themes",
        system_icons_dir=sys_icons,
    )
    rep = engine.apply(
        sample_wallpapers["sunset_cyber"],
        accent_override="#3d7bff",
        only_targets=("icons",),
        icon_base="Humanity-Dark",
    )
    assert rep.ok

    out_dir = isolated_paths.icons_dir / rep.icon_theme_name
    assert not (out_dir / "places" / "48" / "should-not-merge.svg").exists()

    # Inherited 48/folder.svg exists and is recolored away from orange
    inherited_48 = out_dir / "places" / "48" / "folder.svg"
    assert inherited_48.is_file()
    inherited_txt = inherited_48.read_text(encoding="utf-8").lower()
    for orig_hex in ("#e9b96e", "#ce5c00", "#8f5902"):
        assert orig_hex not in inherited_txt

    # External symlink at 22/folder.svg must be dereferenced & recolored (NOT a symlink!)
    ext_22 = out_dir / "places" / "22" / "folder.svg"
    assert ext_22.is_file()
    assert not ext_22.is_symlink()
    ext_22_txt = ext_22.read_text(encoding="utf-8").lower()
    for orig_hex in ("#e9b96e", "#ce5c00", "#8f5902"):
        assert orig_hex not in ext_22_txt

    # 16/folder.svg from child theme is also recolored
    child_16_txt = (out_dir / "places" / "16" / "folder.svg").read_text(encoding="utf-8").lower()
    assert "#ce5c00" not in child_16_txt

    # index.theme marks all SVG directories as Type=Scalable
    idx = (out_dir / "index.theme").read_text(encoding="utf-8")
    for sec in ("[places/16]", "[places/22]", "[places/48]"):
        assert sec in idx
    assert idx.count("Type=Scalable") == 3
    assert "Type=Fixed" not in idx


def test_dark_mode_surface_and_mint_green_brightness_alignment(
    sample_wallpapers: dict[str, Path],
    tmp_path: Path,
) -> None:
    from pigmint.oklab import rgb_to_oklch
    from pigmint.targets.cinnamon_gtk import _MINT_GREEN_BASE_L, _THEME_CACHE_VERSION

    assert _MINT_GREEN_BASE_L == 0.725
    assert _THEME_CACHE_VERSION == "v5"

    pal = extract_palette(sample_wallpapers["sunset_cyber"], mode="dark", accent_override="#3d7bff")
    acc_l = rgb_to_oklch(hex_to_rgb(pal.accent))[0]
    bg_l = rgb_to_oklch(hex_to_rgb(pal.background))[0]

    css = (
        ".bg { background-color: #2f2f2f; }\n"
        ".fg { color: #d3d3d3; }\n"
        ".acc { background-color: #92b372; }\n"
    )
    out = remap_css_colors(css, pal, {})
    found = re.findall(r"#[0-9a-fA-F]{6}", out)
    assert len(found) == 3
    remapped_bg_hex, remapped_fg_hex, remapped_acc_hex = found

    remapped_bg_l = rgb_to_oklch(hex_to_rgb(remapped_bg_hex))[0]
    remapped_fg_l = rgb_to_oklch(hex_to_rgb(remapped_fg_hex))[0]
    remapped_acc_l = rgb_to_oklch(hex_to_rgb(remapped_acc_hex))[0]

    # #2f2f2f (L~0.305) shifts close to dark wallpaper background lightness (within 0.04)
    assert abs(remapped_bg_l - bg_l) < 0.04
    # Foreground text #d3d3d3 (L >= 0.66) stays high-contrast and crisp
    assert remapped_fg_l > 0.80
    # Mint-Y green #92b372 (L~0.726) remaps accurately near palette.accent without over-brightening
    assert abs(remapped_acc_l - acc_l) < 0.04

    # Pure gray PNG asset also shifts lightness when surface_tint == 0 in dark mode
    pal_notint = extract_palette(
        sample_wallpapers["sunset_cyber"],
        mode="dark",
        surface_tint=0.0,
        accent_override="#3d7bff",
    )
    src_png = tmp_path / "gray.png"
    dst_png = tmp_path / "gray_out.png"
    Image.new("RGBA", (8, 8), (47, 47, 47, 255)).save(src_png)
    remap_png_accent(src_png, dst_png, pal_notint, {})
    with Image.open(dst_png) as im:
        out_rgb = im.getpixel((0, 0))[:3]
    assert out_rgb != (47, 47, 47)
    assert rgb_to_oklch(out_rgb)[0] < rgb_to_oklch((47, 47, 47))[0]


def test_light_mode_replaces_gtk_dark_css_and_updates_settings_ini_with_reset(
    sample_wallpapers: dict[str, Path],
    isolated_paths: PigmintPaths,
    fake_gsettings: FakeGSettingsClient,
    tmp_path: Path,
) -> None:
    sys_themes = tmp_path / "sys_themes_light"
    mint_y = sys_themes / "Mint-Y"
    (mint_y / "cinnamon").mkdir(parents=True)
    (mint_y / "gtk-3.0").mkdir(parents=True)
    (mint_y / "gtk-4.0").mkdir(parents=True)
    (mint_y / "cinnamon" / "cinnamon.css").write_text(".panel-top { background-color: #efefef; }\n", encoding="utf-8")
    (mint_y / "gtk-3.0" / "gtk.css").write_text("window { background-color: #f5f5f5; color: #222222; }\n", encoding="utf-8")
    (mint_y / "gtk-3.0" / "gtk-dark.css").write_text("window { background-color: #2f2f2f; color: #d3d3d3; }\n", encoding="utf-8")
    (mint_y / "gtk-4.0" / "gtk.css").write_text("window { background-color: #f5f5f5; color: #222222; }\n", encoding="utf-8")
    # Symlink variant for gtk-4.0/gtk-dark.css
    dark_target = tmp_path / "external-dark.css"
    dark_target.write_text("window { background-color: #1e1e1e; }\n", encoding="utf-8")
    (mint_y / "gtk-4.0" / "gtk-dark.css").symlink_to(dark_target)

    xdg_config = isolated_paths.config_dir.parent
    gtk3_ini = xdg_config / "gtk-3.0" / "settings.ini"
    gtk4_ini = xdg_config / "gtk-4.0" / "settings.ini"
    gtk3_ini.parent.mkdir(parents=True, exist_ok=True)
    gtk3_ini.write_text(
        "# user gtk3 comment\n"
        "[Settings]\n"
        "gtk-font-name=Ubuntu 10\n"
        "gtk-application-prefer-dark-theme=1\n",
        encoding="utf-8",
    )

    engine = PigmintEngine(
        paths=isolated_paths,
        config=PigmintConfig(),
        gsettings=fake_gsettings,
        system_themes_dir=sys_themes,
        system_icons_dir=tmp_path / "no_icons",
    )
    rep = engine.apply(
        sample_wallpapers["nordic_snow"],
        mode="light",
        only_targets=("cinnamon_gtk",),
    )
    assert rep.ok
    assert rep.palette.mode == "light"
    assert fake_gsettings.get("org.x.apps.portal", "color-scheme") == "prefer-light"
    assert fake_gsettings.get("org.gnome.desktop.interface", "color-scheme") == "prefer-light"

    theme_dir = isolated_paths.themes_dir / rep.theme_name
    for rel in ("gtk-3.0/gtk-dark.css", "gtk-4.0/gtk-dark.css"):
        dark_file = theme_dir / rel
        assert dark_file.is_file()
        assert not dark_file.is_symlink()
        assert dark_file.read_text(encoding="utf-8") == '@import url("gtk.css");\n'

    # .nemo-desktop-window transparency preserved in gtk-3.0/gtk.css
    gtk3_css = (theme_dir / "gtk-3.0" / "gtk.css").read_text(encoding="utf-8")
    assert "window.background:not(.nemo-desktop-window):not(.popup)" in gtk3_css
    assert "background-color: transparent;" in gtk3_css

    # settings.ini updated cleanly preserving comments and unrelated keys
    gtk3_after = gtk3_ini.read_text(encoding="utf-8")
    assert "# user gtk3 comment" in gtk3_after
    assert "gtk-font-name=Ubuntu 10" in gtk3_after
    assert "gtk-application-prefer-dark-theme=0" in gtk3_after
    assert "gtk-application-prefer-dark-theme=0" in gtk4_ini.read_text(encoding="utf-8")

    # Reset restores original gtk-application-prefer-dark-theme=1 in gtk-3.0 and removes newly-created gtk-4.0 file
    engine.reset()
    gtk3_reset = gtk3_ini.read_text(encoding="utf-8")
    assert "# user gtk3 comment" in gtk3_reset
    assert "gtk-font-name=Ubuntu 10" in gtk3_reset
    assert "gtk-application-prefer-dark-theme=1" in gtk3_reset
    assert not gtk4_ini.exists()


def test_t3code_target_apply_not_detected_malformed_and_reset(
    sample_wallpapers: dict[str, Path],
    isolated_paths: PigmintPaths,
    fake_gsettings: FakeGSettingsClient,
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.delenv("PIGMINT_T3_USERDATA_DIR", raising=False)
    engine = PigmintEngine(
        paths=isolated_paths,
        config=PigmintConfig(),
        gsettings=fake_gsettings,
        system_themes_dir=tmp_path / "no_themes",
        system_icons_dir=tmp_path / "no_icons",
    )

    # 1. Not detected: renders current/t3code-theme.json cleanly without creating ~/.t3
    rep_missing = engine.apply(sample_wallpapers["sunset_cyber"], only_targets=("t3code",))
    assert rep_missing.ok
    assert "not detected" in rep_missing.results[0].message.lower()
    rendered_file = isolated_paths.current_dir / "t3code-theme.json"
    assert rendered_file.is_file()
    rendered_data = json.loads(rendered_file.read_text(encoding="utf-8"))
    from pigmint.oklab import rgb_to_oklch

    assert rendered_data["version"] == 1
    assert rendered_data["name"] == "Pigmint"
    assert rendered_data["appearance"] == "dark"
    assert rendered_data["accent"] == rep_missing.palette.accent
    # Dark mode T3 Code canvas sits in the comfortable Tokyo Night / Catppuccin band (L≈0.22..0.27)
    canvas_l = rgb_to_oklch(hex_to_rgb(rendered_data["canvas"]))[0]
    bg_l = rgb_to_oklch(hex_to_rgb(rep_missing.palette.background))[0]
    assert 0.22 <= canvas_l <= 0.27
    assert canvas_l >= bg_l
    assert rendered_data["colors"]["messageAction"] == rep_missing.palette.accent
    assert rendered_data["variants"]["light"] == rendered_data["colors"]
    assert "sidebarRowSelected" in rendered_data["colors"]
    assert "terminalSelection" in rendered_data["colors"]
    assert not (isolated_paths.home / ".t3").exists()

    # Clear backup so next run captures a fresh backup with T3 Code present
    if isolated_paths.backup_file.exists():
        isolated_paths.backup_file.unlink()

    # 2. Detected with existing unrelated settings and NO prior defaultTheme
    t3_userdata = isolated_paths.home / ".t3" / "userdata"
    t3_userdata.mkdir(parents=True)
    settings_path = t3_userdata / "settings.json"
    settings_path.write_text(json.dumps({"fontSize": 15, "sidebarOpen": True}, indent=2) + "\n", encoding="utf-8")

    rep_apply = engine.apply(sample_wallpapers["nordic_snow"], mode="light", only_targets=("t3code",))
    assert rep_apply.ok
    theme_path = t3_userdata / "themes" / "pigmint.json"
    assert theme_path.is_file()
    theme_json = json.loads(theme_path.read_text(encoding="utf-8"))
    assert theme_json["appearance"] == "light"
    assert rgb_to_oklch(hex_to_rgb(theme_json["canvas"]))[0] >= 0.90
    assert theme_json["variants"]["dark"] == theme_json["colors"]
    after_settings = json.loads(settings_path.read_text(encoding="utf-8"))
    assert after_settings["fontSize"] == 15
    assert after_settings["sidebarOpen"] is True
    assert after_settings["defaultTheme"] == "pigmint"
    assert after_settings["defaultAppearance"] == "light"
    assert after_settings["defaultThemeSetAt"].endswith("Z")
    assert after_settings["defaultAppearanceSetAt"].endswith("Z")

    # Reset removes pigmint.json and pops all 4 keys that were originally absent
    engine.reset()
    assert not theme_path.exists()
    reset_settings = json.loads(settings_path.read_text(encoding="utf-8"))
    assert reset_settings == {"fontSize": 15, "sidebarOpen": True}

    # 3. Detected with prior defaultTheme value -> reset restores prior value
    settings_path.write_text(
        json.dumps(
            {
                "fontSize": 15,
                "defaultTheme": "midnight",
                "defaultThemeSetAt": "2026-01-01T00:00:00.000Z",
                "defaultAppearance": "dark",
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    rep_apply2 = engine.apply(sample_wallpapers["sunset_cyber"], only_targets=("t3code",))
    assert rep_apply2.ok
    engine.reset()
    assert not theme_path.exists()
    restored = json.loads(settings_path.read_text(encoding="utf-8"))
    assert restored["defaultTheme"] == "midnight"
    assert restored["defaultThemeSetAt"] == "2026-01-01T00:00:00.000Z"
    assert restored["defaultAppearance"] == "dark"
    assert "defaultAppearanceSetAt" not in restored

    # 4. Malformed settings.json is NEVER overwritten
    malformed = "{ not valid json"
    settings_path.write_text(malformed, encoding="utf-8")
    rep_bad = engine.apply(sample_wallpapers["sunset_cyber"], only_targets=("t3code",))
    assert rep_bad.ok
    assert "malformed" in rep_bad.results[0].message.lower()
    assert settings_path.read_text(encoding="utf-8") == malformed
    assert theme_path.is_file()


def test_chromium_policy_color_matches_dark_and_light_surface_brightness(
    sample_wallpapers: dict[str, Path],
    isolated_paths: PigmintPaths,
    fake_gsettings: FakeGSettingsClient,
    tmp_path: Path,
    monkeypatch,
) -> None:
    from pigmint.oklab import rgb_to_oklch

    policy_dir = tmp_path / "managed_policies"
    policy_dir.mkdir()
    monkeypatch.setenv("PIGMINT_CHROMIUM_POLICY_DIRS", str(policy_dir))

    engine = PigmintEngine(
        paths=isolated_paths,
        config=PigmintConfig(),
        gsettings=fake_gsettings,
        system_themes_dir=tmp_path / "no_themes",
        system_icons_dir=tmp_path / "no_icons",
    )

    # Dark mode with a vivid crimson/coral accent must NOT blast bright red into BrowserThemeColor
    # and keeps calm OKLab chroma so Chromium's HSL lifter stays refined rather than neon
    rep_dark = engine.apply(
        sample_wallpapers["sunset_cyber"],
        mode="dark",
        accent_override="#f26b78",
        only_targets=("chromium",),
    )
    assert rep_dark.ok
    dark_policy = json.loads((policy_dir / "pigmint-color.json").read_text(encoding="utf-8"))
    assert dark_policy["BrowserColorScheme"] == "dark"
    dark_l, dark_c, _ = rgb_to_oklch(hex_to_rgb(dark_policy["BrowserThemeColor"]))
    assert dark_policy["BrowserThemeColor"] != rep_dark.palette.accent
    assert 0.21 <= dark_l <= 0.26
    assert dark_c <= 0.022

    # Light mode must emit a genuinely light softly-tinted BrowserThemeColor
    rep_light = engine.apply(
        sample_wallpapers["nordic_snow"],
        mode="light",
        accent_override="#008cbf",
        only_targets=("chromium",),
    )
    assert rep_light.ok
    light_policy = json.loads((policy_dir / "pigmint-color.json").read_text(encoding="utf-8"))
    assert light_policy["BrowserColorScheme"] == "light"
    light_l, light_c, _ = rgb_to_oklch(hex_to_rgb(light_policy["BrowserThemeColor"]))
    assert light_policy["BrowserThemeColor"] != rep_light.palette.accent
    assert light_l >= 0.91
    assert light_c <= 0.025


def test_custom_accent_override_keeps_ansi_semantic_swatches_stable(
    sample_wallpapers: dict[str, Path],
) -> None:
    wp = sample_wallpapers["sunset_cyber"]
    base = extract_palette(wp, mode="dark")
    # Pick a muted/neutral custom accent; Red/Green/Yellow/Blue/Magenta/Cyan must stay unchanged
    overridden = extract_palette(wp, mode="dark", accent_override="#6c7086")
    for role in ("red", "green", "yellow", "blue", "magenta", "cyan"):
        assert getattr(overridden, role) == getattr(base, role)


def test_t3code_and_antigravity_preserve_blue_backdrop_with_complementary_orange_accent() -> None:
    """Complementary warm accent on a cool twilight wallpaper must NOT flip app surfaces to brown."""
    from pigmint.oklab import rgb_to_oklch
    from pigmint.palette import build_palette_from_colors
    from pigmint.targets.antigravity import build_antigravity_theme_dict
    from pigmint.targets.t3code import build_t3code_theme_dict

    pal = build_palette_from_colors(
        accent="#eb8a36",
        background_seed="#243a68",
        mode="dark",
    )
    t3 = build_t3code_theme_dict(pal)
    agy = build_antigravity_theme_dict(pal)

    bg_L, bg_C, bg_H = rgb_to_oklch(hex_to_rgb(pal.background))
    t3_L, t3_C, t3_H = rgb_to_oklch(hex_to_rgb(t3["colors"]["canvas"]))
    t3_sb_L, t3_sb_C, t3_sb_H = rgb_to_oklch(hex_to_rgb(t3["colors"]["sidebar"]))
    agy_L, agy_C, agy_H = rgb_to_oklch(hex_to_rgb(agy["seeds"]["background"]))

    # All three surfaces must stay in the cool blue/indigo hue sector (~230°-295°), not orange/brown (~40°-80°)
    for hue in (bg_H, t3_H, t3_sb_H, agy_H):
        assert 220.0 <= hue <= 300.0
    assert t3_C >= 0.015
    assert agy_C >= 0.015
    assert abs(t3_L - agy_L) <= 0.02
    assert 0.22 <= t3_L <= 0.27
    assert 0.22 <= agy_L <= 0.27


def test_watcher_uses_stdbuf_writes_pid_and_toggles_autostart(
    isolated_paths: PigmintPaths,
    fake_gsettings: FakeGSettingsClient,
    monkeypatch,
    tmp_path: Path,
) -> None:
    import signal
    import sys
    import time

    from pigmint.watcher import (
        is_watcher_running,
        set_watcher_autostart,
        stop_watcher,
    )

    monkeypatch.setenv("PIGMINT_SKIP_SYSTEMCTL", "1")

    # 1. WallpaperWatcher.run() prepends `stdbuf -oL` when available and writes PID to watcher.lock
    captured_cmds: list[list[str]] = []

    class _FakeProc:
        def __init__(self) -> None:
            self.stdout = iter([])
            self._rc = 1

        def poll(self):
            return self._rc

        def terminate(self) -> None:
            pass

        def wait(self, timeout=None):
            return self._rc

        def kill(self) -> None:
            pass

    def _fake_popen(cmd, **_kwargs):
        captured_cmds.append(list(cmd))
        return _FakeProc()

    with monkeypatch.context() as mp:
        mp.setattr("pigmint.watcher.shutil.which", lambda name: "/usr/bin/stdbuf" if name == "stdbuf" else None)
        mp.setattr("pigmint.watcher.subprocess.Popen", _fake_popen)

        engine = PigmintEngine(
            paths=isolated_paths,
            config=PigmintConfig(),
            gsettings=fake_gsettings,
            system_themes_dir=tmp_path / "no_themes",
            system_icons_dir=tmp_path / "no_icons",
        )
        watcher = WallpaperWatcher(engine, debounce_ms=50)
        rc = watcher.run()
    assert rc == 1
    assert captured_cmds == [
        ["/usr/bin/stdbuf", "-oL", "gsettings", "monitor", "org.cinnamon.desktop.background", "picture-uri"]
    ]
    assert isolated_paths.watcher_lock_file.read_text(encoding="utf-8").strip() == str(os.getpid())

    # 2. stop_watcher() refuses to kill an unrelated PID (cmdline without "pigmint")
    isolated_paths.state_dir.mkdir(parents=True, exist_ok=True)
    helper_script_unrelated = (
        "import fcntl, os, sys, time; "
        "f = open(sys.argv[1], 'w'); "
        "fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB); "
        "f.write(f'{os.getpid()}\\n'); f.flush(); "
        "time.sleep(10)"
    )
    unrelated_proc = subprocess.Popen(
        [sys.executable, "-c", helper_script_unrelated, str(isolated_paths.watcher_lock_file)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and not is_watcher_running(isolated_paths):
            time.sleep(0.05)
        assert is_watcher_running(isolated_paths)

        # Mock /proc/<pid>/cmdline to simulate an unrelated recycled PID (venv path itself contains "pigmint")
        real_read_bytes = Path.read_bytes

        def _fake_read_bytes(self: Path) -> bytes:
            if self == Path(f"/proc/{unrelated_proc.pid}/cmdline"):
                return b"/usr/bin/sleep\x0010\x00"
            return real_read_bytes(self)

        killed_pids: list[int] = []
        real_kill = os.kill

        def _spy_kill(pid: int, sig: int) -> None:
            killed_pids.append(pid)
            real_kill(pid, sig)

        with monkeypatch.context() as mp:
            mp.setattr(Path, "read_bytes", _fake_read_bytes)
            mp.setattr("pigmint.watcher.os.kill", _spy_kill)
            mp.setattr("pigmint.watcher.time.sleep", lambda _s: None)
            assert stop_watcher(isolated_paths) is False
        assert unrelated_proc.poll() is None
        assert killed_pids == []
    finally:
        unrelated_proc.send_signal(signal.SIGTERM)
        unrelated_proc.wait(timeout=3)

    # 3. stop_watcher() succeeds on a real subprocess holding the lock with "pigmint" in cmdline
    helper_script_pigmint = (
        "# pigmint watcher mock\n"
        "import fcntl, os, sys, time\n"
        "f = open(sys.argv[1], 'w')\n"
        "fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
        "f.write(f'{os.getpid()}\\n'); f.flush()\n"
        "time.sleep(10)\n"
    )
    watcher_proc = subprocess.Popen(
        [sys.executable, "-c", helper_script_pigmint, str(isolated_paths.watcher_lock_file)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and not is_watcher_running(isolated_paths):
            time.sleep(0.05)
        assert is_watcher_running(isolated_paths)
        assert stop_watcher(isolated_paths) is True
        assert watcher_proc.wait(timeout=3) != 0 or watcher_proc.returncode is not None
        assert not is_watcher_running(isolated_paths)
    finally:
        if watcher_proc.poll() is None:
            watcher_proc.kill()
            watcher_proc.wait(timeout=3)

    # 3b. stop_watcher() ALSO stops a legacy watcher holding an empty 0-byte watcher.lock
    legacy_script = (
        "# pigmint legacy watcher mock\n"
        "import fcntl, sys, time\n"
        "f = open(sys.argv[1], 'w')\n"
        "fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
        "time.sleep(10)\n"
    )
    legacy_proc = subprocess.Popen(
        [sys.executable, "-c", legacy_script, str(isolated_paths.watcher_lock_file)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and not is_watcher_running(isolated_paths):
            time.sleep(0.05)
        assert is_watcher_running(isolated_paths)
        assert isolated_paths.watcher_lock_file.read_text(encoding="utf-8") == ""
        assert stop_watcher(isolated_paths) is True
        legacy_proc.wait(timeout=3)
        assert not is_watcher_running(isolated_paths)
    finally:
        if legacy_proc.poll() is None:
            legacy_proc.kill()
            legacy_proc.wait(timeout=3)

    # 4. set_watcher_autostart() inserts and toggles X-GNOME-Autostart-enabled cleanly
    autostart_dir = isolated_paths.config_dir.parent / "autostart"
    autostart_dir.mkdir(parents=True, exist_ok=True)
    desktop = autostart_dir / "pigmint-watcher.desktop"
    desktop.write_text("[Desktop Entry]\nType=Application\nName=Pigmint Watcher\n", encoding="utf-8")

    set_watcher_autostart(isolated_paths, False)
    content = desktop.read_text(encoding="utf-8")
    assert "Name=Pigmint Watcher" in content
    assert content.count("X-GNOME-Autostart-enabled=false") == 1

    set_watcher_autostart(isolated_paths, True)
    content = desktop.read_text(encoding="utf-8")
    assert "Name=Pigmint Watcher" in content
    assert "X-GNOME-Autostart-enabled=false" not in content
    assert content.count("X-GNOME-Autostart-enabled=true") == 1


def test_config_wallpaper_dirs_and_extra_wallpapers_roundtrip_and_cycle(
    sample_wallpapers: dict[str, Path],
    isolated_paths: PigmintPaths,
    fake_gsettings: FakeGSettingsClient,
    tmp_path: Path,
    monkeypatch,
) -> None:
    custom_dir = tmp_path / "My Wallpapers"
    custom_dir.mkdir()
    wp_in_dir = custom_dir / "dir wall 1.png"
    wp_in_dir.write_bytes(sample_wallpapers["sunset_cyber"].read_bytes())

    extra_dir = tmp_path / "Single Shots"
    extra_dir.mkdir()
    extra_wp = extra_dir / "extra wall 2.png"
    extra_wp.write_bytes(sample_wallpapers["ocean_forest"].read_bytes())

    # Include duplicates and empty strings to verify validate() cleaning
    cfg = PigmintConfig(
        wallpaper_dirs=[str(custom_dir), "", f"  {custom_dir}  "],
        extra_wallpapers=[str(extra_wp), "   ", str(extra_wp)],
    )
    cfg.save(isolated_paths.config_file)

    loaded = PigmintConfig.load(isolated_paths.config_file)
    assert loaded.wallpaper_dirs == [str(custom_dir)]
    assert loaded.extra_wallpapers == [str(extra_wp)]

    # Isolate system backgrounds dir so cycle_wallpaper only sees our configured sources
    empty_sys_bg = tmp_path / "empty_sys_bg"
    empty_sys_bg.mkdir()
    monkeypatch.setattr("pigmint.engine._SYSTEM_BACKGROUNDS_DIR", empty_sys_bg)

    engine = PigmintEngine(
        paths=isolated_paths,
        config=loaded,
        gsettings=fake_gsettings,
        system_themes_dir=tmp_path / "no_themes",
        system_icons_dir=tmp_path / "no_icons",
    )

    rep1 = engine.cycle_wallpaper()
    assert rep1.ok
    picked1 = Path(rep1.palette.wallpaper).resolve()

    rep2 = engine.cycle_wallpaper()
    assert rep2.ok
    picked2 = Path(rep2.palette.wallpaper).resolve()

    assert {picked1, picked2} == {wp_in_dir.resolve(), extra_wp.resolve()}

    # Third cycle wraps around (only 2 unique candidates even with duplicates in config)
    rep3 = engine.cycle_wallpaper()
    assert rep3.ok
    assert Path(rep3.palette.wallpaper).resolve() == picked1


def test_antigravity_target_app_plugin_cli_and_reset(
    sample_wallpapers: dict[str, Path],
    isolated_paths: PigmintPaths,
    fake_gsettings: FakeGSettingsClient,
    tmp_path: Path,
    monkeypatch,
) -> None:
    import shutil

    from pigmint.oklab import contrast_ratio

    monkeypatch.delenv("PIGMINT_ANTIGRAVITY_GEMINI_DIR", raising=False)
    engine = PigmintEngine(
        paths=isolated_paths,
        config=PigmintConfig(),
        gsettings=fake_gsettings,
        system_themes_dir=tmp_path / "no_themes",
        system_icons_dir=tmp_path / "no_icons",
    )

    # 1. Not detected: renders current/antigravity-theme.json cleanly without creating ~/.gemini
    rep_missing = engine.apply(sample_wallpapers["sunset_cyber"], only_targets=("antigravity",))
    assert rep_missing.ok
    assert "not detected" in rep_missing.results[0].message.lower()
    rendered_file = isolated_paths.current_dir / "antigravity-theme.json"
    assert rendered_file.is_file()
    rendered_data = json.loads(rendered_file.read_text(encoding="utf-8"))
    assert rendered_data["label"] == "Pigmint"
    assert rendered_data["mode"] == "dark"
    assert not (isolated_paths.home / ".gemini").exists()

    # Clear backup so next apply captures a fresh backup with ~/.gemini present
    if isolated_paths.backup_file.exists():
        isolated_paths.backup_file.unlink()

    # 2. Detected: Antigravity App plugin + CLI directory with existing colorScheme
    gemini_dir = isolated_paths.home / ".gemini"
    cli_dir = gemini_dir / "antigravity-cli"
    cli_dir.mkdir(parents=True)
    cli_settings = cli_dir / "settings.json"
    cli_settings.write_text(
        json.dumps({"colorScheme": "tokyo night", "editor": "nvim"}, indent=2) + "\n",
        encoding="utf-8",
    )

    rep_apply = engine.apply(sample_wallpapers["sunset_cyber"], mode="dark", only_targets=("antigravity",))
    assert rep_apply.ok

    plugin_dir = gemini_dir / "config" / "plugins" / "pigmint"
    manifest = json.loads((plugin_dir / "plugin.json").read_text(encoding="utf-8"))
    assert manifest["name"] == "pigmint"
    assert manifest["displayName"] == "Pigmint"
    assert manifest["category"] == "themes"
    assert manifest["logo"] == "assets/logo.svg"
    assert (plugin_dir / "assets" / "logo.svg").is_file()

    # Both paired dark + light theme files exist, share label "Pigmint", and satisfy WCAG AA
    for mode_name in ("dark", "light"):
        t_data = json.loads((plugin_dir / "themes" / f"pigmint-{mode_name}.json").read_text(encoding="utf-8"))
        assert t_data["id"] == f"pigmint-{mode_name}"
        assert t_data["label"] == "Pigmint"
        assert t_data["mode"] == mode_name
        seeds = t_data["seeds"]
        assert contrast_ratio(seeds["foreground"], seeds["background"]) >= 7.0
        assert contrast_ratio(seeds["foreground"], seeds["card"]) >= 7.0
        assert contrast_ratio(seeds["primaryForeground"], seeds["primary"]) >= 4.5
        assert contrast_ratio(seeds["link"], seeds["background"]) >= 4.5
        assert contrast_ratio(seeds["link"], seeds["card"]) >= 4.5
        assert contrast_ratio(t_data["syntax"]["comment"], seeds["background"]) >= 3.0

    # If `agy` is installed on the host, verify strict official plugin validation passes with 0 errors/warnings
    agy_bin = shutil.which("agy")
    if agy_bin:
        val = subprocess.run(
            [agy_bin, "plugin", "validate", "--strict", str(plugin_dir)],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        assert val.returncode == 0, f"agy plugin validate --strict failed:\n{val.stdout}\n{val.stderr}"

    # CLI theme and settings.json synced cleanly preserving unrelated keys
    cli_theme = cli_dir / "themes" / "pigmint.json"
    assert cli_theme.is_file()
    cli_theme_data = json.loads(cli_theme.read_text(encoding="utf-8"))
    assert cli_theme_data["name"] == "Pigmint"
    assert cli_theme_data["light"] is False
    assert "accent" in cli_theme_data["colors"]
    assert "keyword" in cli_theme_data["code"]
    after_cli_settings = json.loads(cli_settings.read_text(encoding="utf-8"))
    assert after_cli_settings["colorScheme"] == "Pigmint"
    assert after_cli_settings["editor"] == "nvim"

    # 3. Reset removes plugin dir and CLI theme file, and restores original CLI colorScheme
    engine.reset()
    assert not plugin_dir.exists()
    assert not cli_theme.exists()
    restored_cli_settings = json.loads(cli_settings.read_text(encoding="utf-8"))
    assert restored_cli_settings == {"colorScheme": "tokyo night", "editor": "nvim"}

    # 4. Malformed CLI settings.json is NEVER clobbered
    malformed = "{ broken json"
    cli_settings.write_text(malformed, encoding="utf-8")
    rep_bad = engine.apply(sample_wallpapers["nordic_snow"], mode="light", only_targets=("antigravity",))
    assert rep_bad.ok
    assert "malformed" in rep_bad.results[0].message.lower()
    assert cli_settings.read_text(encoding="utf-8") == malformed
    assert (plugin_dir / "themes" / "pigmint-light.json").is_file()


def test_pigmint_doctor_cli_and_json_report(
    isolated_paths: PigmintPaths,
    fake_gsettings: FakeGSettingsClient,
    tmp_path: Path,
    monkeypatch,
    capsys,
) -> None:
    from pigmint.cli import main as cli_main
    from pigmint.doctor import format_doctor_report, run_doctor

    sys_themes = tmp_path / "themes"
    (sys_themes / "Mint-Y").mkdir(parents=True)
    (sys_themes / "Mint-Y-Dark").mkdir(parents=True)
    sys_icons = tmp_path / "icons"
    (sys_icons / "Mint-Y" / "places" / "48").mkdir(parents=True)
    (isolated_paths.home / ".t3" / "userdata").mkdir(parents=True)
    (isolated_paths.home / ".gemini" / "config" / "plugins").mkdir(parents=True)

    rep = run_doctor(
        isolated_paths,
        system_themes_dir=sys_themes,
        system_icons_dir=sys_icons,
        gsettings=fake_gsettings,
    )
    assert rep["ok"] is True
    assert rep["version"] == "1.0.0"
    apps = {a["name"]: a for a in rep["apps"]}
    assert apps["t3code"]["detected"] is True
    assert apps["antigravity"]["detected"] is True
    text = format_doctor_report(rep)
    assert "Pigmint Doctor (v1.0.0)" in text
    assert "Mint-Y & Mint-Y-Dark found" in text

    monkeypatch.setenv("HOME", str(isolated_paths.home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(isolated_paths.config_dir.parent))
    monkeypatch.setenv("XDG_DATA_HOME", str(isolated_paths.data_dir.parent))
    monkeypatch.setenv("XDG_CACHE_HOME", str(isolated_paths.cache_dir.parent))
    rc = cli_main(["doctor", "--json"])
    assert rc == 0
    parsed = json.loads(capsys.readouterr().out)
    assert parsed["version"] == "1.0.0"
    assert isinstance(parsed["checks"], list)
    assert isinstance(parsed["apps"], list)


def test_qa_regressions_partial_apply_deleted_wallpaper_load_and_config_field_fallback(
    sample_wallpapers: dict[str, Path],
    isolated_paths: PigmintPaths,
    fake_gsettings: FakeGSettingsClient,
    tmp_path: Path,
) -> None:
    # 1. Single bad numeric field in config.toml preserves other valid fields
    cfg_path = isolated_paths.config_file
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(
        'mode = "light"\nicon_base = "Mint-L"\nsurface_tint = "not-a-number"\n',
        encoding="utf-8",
    )
    cfg = PigmintConfig.load(cfg_path)
    assert cfg.mode == "light"
    assert cfg.icon_base == "Mint-L"
    assert cfg.surface_tint == 0.45

    engine = PigmintEngine(
        paths=isolated_paths,
        config=PigmintConfig(),
        gsettings=fake_gsettings,
        system_themes_dir=tmp_path / "no_themes",
        system_icons_dir=tmp_path / "no_icons",
    )

    # 2. Partial apply (--only terminals) does NOT clobber active wallpaper state
    wp_copy = tmp_path / "ephemeral_wp.png"
    wp_copy.write_bytes(sample_wallpapers["sunset_cyber"].read_bytes())
    rep1 = engine.apply(wp_copy, only_targets=("wallpaper", "cinnamon_gtk"))
    assert rep1.ok
    engine.save_theme("ephemeral")

    rep_partial = engine.apply(sample_wallpapers["ocean_forest"], only_targets=("terminals",))
    assert rep_partial.ok
    state = load_state(isolated_paths)
    assert state["wallpaper"] == str(wp_copy.resolve())

    # 3. load_theme() still succeeds via saved colors.toml even if the original wallpaper was deleted
    wp_copy.unlink()
    rep_loaded = engine.load_theme("ephemeral")
    assert rep_loaded.ok
    assert rep_loaded.palette.accent == rep1.palette.accent
