"""Isolated unit tests for all Mint system targets, engine lifecycle, and watcher."""

from __future__ import annotations

import json
import os
import re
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
from pigmint.targets.cinnamon_gtk import _gtk3_override_css, remap_css_colors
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
        assert theme["color_variant2"] == 1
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

    rc = watcher.run()
    assert rc == 1
    assert popen_kwargs.get("stderr") is None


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
