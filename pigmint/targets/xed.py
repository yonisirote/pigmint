"""Xed (GtkSourceView) editor color scheme target for Linux Mint."""

from __future__ import annotations

from typing import List

from pigmint.targets.base import TargetContext, TargetResult
from pigmint.templates import render_named_template


def apply_xed(ctx: TargetContext) -> TargetResult:
    """Install the generated GtkSourceView scheme and activate it in Xed."""
    if ctx.dry_run:
        return TargetResult(name="xed", status="applied", message="Would write pigmint.xml and set Xed scheme")

    rendered = render_named_template(
        "xed-pigmint.xml.tpl",
        ctx.palette,
        user_templates_dir=ctx.paths.user_templates_dir,
    )
    written: List[str] = []
    for gv in ("gtksourceview-3.0", "gtksourceview-4", "gtksourceview-5"):
        dest = ctx.paths.home / ".local" / "share" / gv / "styles" / "pigmint.xml"
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(rendered, encoding="utf-8")
        written.append(str(dest))

    current_scheme = ctx.gsettings.get("org.x.editor.preferences.editor", "scheme")
    if current_scheme == "pigmint":
        ctx.gsettings.set("org.x.editor.preferences.editor", "scheme", "classic")
    ctx.gsettings.set("org.x.editor.preferences.editor", "scheme", "pigmint")
    return TargetResult(
        name="xed",
        status="applied",
        message="Updated Xed GtkSourceView scheme 'pigmint'",
        files_written=written,
    )


def cleanup_xed(home) -> List[str]:
    """Remove Pigmint-generated GtkSourceView XML scheme files."""
    cleaned: List[str] = []
    for gv in ("gtksourceview-3.0", "gtksourceview-4", "gtksourceview-5"):
        fpath = home / ".local" / "share" / gv / "styles" / "pigmint.xml"
        if fpath.is_file() and not fpath.is_symlink():
            fpath.unlink()
            cleaned.append(str(fpath))
    return cleaned
