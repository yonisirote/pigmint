"""Tests for the Omarchy-compatible template engine and custom user overrides."""

from pathlib import Path

from pigmint.palette import extract_palette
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
