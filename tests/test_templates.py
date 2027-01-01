"""Tests for the Omarchy-compatible template engine and custom user overrides."""

from pathlib import Path

import pytest
from PIL import Image

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10 (Linux Mint 21)
    import tomli as tomllib  # type: ignore[no-redef]

from pigmint.config import DEFAULT_TARGETS, PigmintConfig
from pigmint.palette import Palette, extract_palette
from pigmint.templates import (
    discover_custom_templates,
    render_custom_template,
    render_named_template,
    render_template_string,
)


def test_template_expressions_and_modifiers(sample_wallpapers: dict[str, Path]) -> None:
    pal = extract_palette(sample_wallpapers["sunset_cyber"])
    tpl = (
        "hex={{ accent }}\n"
        "strip={{ accent_strip }}\n"
        "rgb={{ accent_rgb }}\n"
        "rgba={{ accent_rgba 0.5 }}\n"
        "mix={{ mix background accent 0.25 }}\n"
        "mix_strip={{ mix_strip background accent 0.25 }}\n"
        "mix_rgb={{ mix_rgb background accent 0.25 }}\n"
        "light={{ lighten background 0.1 }}\n"
        "dark={{ darken foreground 0.1 }}\n"
        "mode={{ mode }}:{{ is_dark }}\n"
    )
    rendered = render_template_string(tpl, pal)
    assert f"hex={pal.accent}" in rendered
    assert f"strip={pal.accent.lstrip('#')}" in rendered
    assert "rgba=rgba(" in rendered and ", 0.5)" in rendered
    assert "mode=dark:true" in rendered


def test_user_override_and_custom_output_templates(
    sample_wallpapers: dict[str, Path], tmp_path: Path
) -> None:
    pal = extract_palette(sample_wallpapers["ocean_forest"])
    user_tpl_dir = tmp_path / "user_templates"
    user_tpl_dir.mkdir()

    # Override built-in kitty.conf.tpl
    (user_tpl_dir / "kitty.conf.tpl").write_text("custom_kitty={{ accent }}\n", encoding="utf-8")
    assert render_named_template("kitty.conf.tpl", pal, user_templates_dir=user_tpl_dir) == f"custom_kitty={pal.accent}\n"

    # Custom user template with # pigmint-output: header
    out_target = tmp_path / "custom_out" / "mytool.conf"
    custom_tpl = user_tpl_dir / "mytool.conf.tpl"
    custom_tpl.write_text(
        f"# pigmint-output: {out_target}\n" + "accent={{ accent }}\n",
        encoding="utf-8",
    )
    discovered = discover_custom_templates(user_tpl_dir)
    assert len(discovered) == 1
    assert discovered[0].output_path == out_target
    rendered = render_custom_template(discovered[0].template_path, pal)
    assert "pigmint-output" not in rendered
    assert f"accent={pal.accent}" in rendered


def test_colors_toml_template_is_complete_and_escapes_wallpaper(tmp_path: Path) -> None:
    wp = tmp_path / 'wall "quoted" \\backslash.png'
    Image.new("RGB", (32, 32), (90, 140, 210)).save(wp)
    pal = extract_palette(wp, mode="light", surface_tint=0.62, saturation=1.35)

    rendered = render_named_template("colors.toml.tpl", pal)
    parsed = tomllib.loads(rendered)
    direct = tomllib.loads(pal.to_colors_toml())
    assert set(parsed.keys()) == set(direct.keys())
    assert parsed["wallpaper"] == pal.wallpaper
    assert parsed["surface_tint"] == pal.surface_tint
    assert parsed["saturation"] == pal.saturation
    for key in ("surface_tint", "saturation", "accent_hover", "accent_active", "on_accent", "card_bg", "folder_symbol"):
        assert key in parsed
    restored = Palette.from_colors_toml(rendered)
    assert restored.wallpaper == pal.wallpaper
    assert restored.muted == pal.muted


def test_malformed_config_falls_back_cleanly(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cfg_path = tmp_path / "config.toml"
    cfg_path.write_text("mode = [broken\n", encoding="utf-8")

    cfg = PigmintConfig.load(cfg_path)
    assert cfg.mode == "auto"
    assert cfg.targets == DEFAULT_TARGETS
    assert "Warning" in capsys.readouterr().err

    cfg_path.write_text(
        'osc_broadcast = "false"\n[targets]\nxed = "false"\nwallpaper = "true"\n',
        encoding="utf-8",
    )
    cfg2 = PigmintConfig.load(cfg_path)
    assert cfg2.osc_broadcast is False
    assert cfg2.targets["xed"] is False
    assert cfg2.targets["wallpaper"] is True


def test_custom_template_rejects_parent_path_traversal(tmp_path: Path) -> None:
    user_tpl_dir = tmp_path / "user_templates"
    user_tpl_dir.mkdir()
    (user_tpl_dir / "escape.tpl").write_text(
        "# pigmint-output: ../../evil\naccent={{ accent }}\n",
        encoding="utf-8",
    )
    assert discover_custom_templates(user_tpl_dir) == []


def test_builtin_template_fixes(sample_wallpapers: dict[str, Path]) -> None:
    pal = extract_palette(sample_wallpapers["nordic_snow"])

    xed = render_named_template("xed-pigmint.xml.tpl", pal)
    assert f'foreground="#111111" background="{pal.yellow}"' in xed
    assert f'foreground="#ffffff" background="{pal.red}"' in xed

    nvim = render_named_template("neovim.lua.tpl", pal)
    assert 'vim.cmd("highlight clear")' in nvim
    assert 'vim.cmd("syntax reset")' in nvim
    assert 'vim.g.colors_name = "pigmint"' in nvim

    firefox = render_named_template("firefox-chrome.css.tpl", pal)
    assert "--lwt-text-color" in firefox
    assert "--toolbar-color" in firefox
    assert "background-image: none !important" in firefox
    assert ".tab-label" in firefox

    kitty = render_named_template("kitty.conf.tpl", pal)
    assert f"cursor_text_color {pal.background}" in kitty

    alacritty = render_named_template("alacritty.toml.tpl", pal)
    assert f'text = "{pal.background}"' in alacritty
