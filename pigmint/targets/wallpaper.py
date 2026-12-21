"""Desktop wallpaper target for Linux Mint Cinnamon."""

from __future__ import annotations

from pathlib import Path

from pigmint.targets.base import TargetContext, TargetResult


def apply_wallpaper(ctx: TargetContext) -> TargetResult:
    """Set the Cinnamon desktop wallpaper URI when enabled."""
    if not ctx.set_wallpaper:
        return TargetResult(name="wallpaper", status="skipped", message="--no-wallpaper set")

    wallpaper_path = Path(ctx.palette.wallpaper).expanduser().resolve()
    if not wallpaper_path.is_file():
        return TargetResult(
            name="wallpaper",
            status="failed",
            message=f"Wallpaper not found: {wallpaper_path}",
        )

    uri = wallpaper_path.as_uri()
    if ctx.dry_run:
        return TargetResult(name="wallpaper", status="applied", message=f"Would set picture-uri={uri}")

    schema = "org.cinnamon.desktop.background"
    if not ctx.gsettings.has_schema(schema):
        return TargetResult(
            name="wallpaper",
            status="skipped",
            message=f"Schema {schema} not installed",
        )

    ok_uri = ctx.gsettings.set(schema, "picture-uri", uri)
    current_opt = ctx.gsettings.get(schema, "picture-options") or ""
    if current_opt in ("", "none"):
        ctx.gsettings.set(schema, "picture-options", "zoom")
    if ctx.gsettings.has_schema("org.gnome.desktop.background"):
        ctx.gsettings.set("org.gnome.desktop.background", "picture-uri", uri)
        gnome_opt = ctx.gsettings.get("org.gnome.desktop.background", "picture-options") or ""
        if gnome_opt in ("", "none"):
            ctx.gsettings.set("org.gnome.desktop.background", "picture-options", "zoom")
    if not ok_uri:
        return TargetResult(name="wallpaper", status="failed", message="gsettings set picture-uri failed")

    return TargetResult(name="wallpaper", status="applied", message=uri)
