"""Xed (GtkSourceView) editor color scheme target for Linux Mint."""

from __future__ import annotations

from typing import List

from pigmint.targets.base import TargetContext, TargetResult, atomic_write_text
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
        atomic_write_text(dest, rendered)
        written.append(str(dest))

    schema = "org.x.editor.preferences.editor"
    if not ctx.gsettings.has_schema(schema):
        return TargetResult(
            name="xed",
            status="skipped",
            message="Wrote pigmint.xml (Xed schema not present)",
            files_written=written,
        )

    current_scheme = ctx.gsettings.get(schema, "scheme")
    if current_scheme == "pigmint":
        ctx.gsettings.set(schema, "scheme", "classic")
    if not ctx.gsettings.set(schema, "scheme", "pigmint"):
        return TargetResult(
            name="xed",
            status="failed",
            message="Wrote pigmint.xml but failed to set Xed scheme",
            files_written=written,
        )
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
