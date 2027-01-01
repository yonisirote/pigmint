"""Command-line interface for Pigmint."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import List, Optional

from pigmint import __version__
from pigmint.config import DEFAULT_TARGETS, PigmintConfig
from pigmint.engine import PigmintEngine
from pigmint.oklab import hex_to_rgb
from pigmint.palette import EXTRACT_MODES, Palette
from pigmint.state import PigmintPaths, load_state
from pigmint.templates import render_named_template
from pigmint.watcher import WallpaperWatcher


def _validate_range(name: str, value: Optional[float], low: float, high: float) -> Optional[float]:
    if value is None:
        return None
    if not (low <= value <= high):
        raise ValueError(f"{name} must be between {low:g} and {high:g} (got {value:g})")
    return value


def _ansi_swatch(hex_color: str, label: str = "   ") -> str:
    r, g, b = hex_to_rgb(hex_color)
    return f"\033[48;2;{r};{g};{b}m{label}\033[0m"


def _print_palette_preview(palette: Palette) -> None:
    print(f"Wallpaper : {palette.wallpaper}")
    print(
        f"Mode      : {palette.mode}  |  Extract: {palette.extract_mode}  |  "
        f"Tint: {palette.surface_tint:.2f}  |  Sat: {palette.saturation:.2f}  |  "
        f"Hue: {palette.hue_shift:+.0f}°"
    )
    print(f"Contrast  : fg/bg {palette.fg_bg_contrast:.2f}:1  |  on-accent/accent {palette.on_accent_contrast:.2f}:1")
    print()
    core = [
        ("accent", palette.accent),
        ("secondary", palette.secondary),
        ("tertiary", palette.tertiary),
        ("bg", palette.background),
        ("panel", palette.panel_bg),
        ("fg", palette.foreground),
        ("folder", palette.folder_body),
    ]
    for name, val in core:
        print(f"  {_ansi_swatch(val, '    ')} {name:<10} {val}")
    print()
    row1 = "  " + " ".join(_ansi_swatch(getattr(palette, f"color{i}"), f" {i:<2}") for i in range(8))
    row2 = "  " + " ".join(_ansi_swatch(getattr(palette, f"color{i}"), f" {i:<2}") for i in range(8, 16))
    print("ANSI 0..7 :")
    print(row1)
    print("ANSI 8..15:")
    print(row2)


def _print_apply_report(report: object, as_json: bool) -> int:
    """Print an ApplyReport as JSON or human-readable table and return exit code."""
    if as_json:
        payload = {
            "ok": report.ok,  # type: ignore[attr-defined]
            "dry_run": report.dry_run,  # type: ignore[attr-defined]
            "skipped": report.skipped,  # type: ignore[attr-defined]
            "theme_name": report.theme_name,  # type: ignore[attr-defined]
            "icon_theme_name": report.icon_theme_name,  # type: ignore[attr-defined]
            "mode": report.palette.mode,  # type: ignore[attr-defined]
            "accent": report.palette.accent,  # type: ignore[attr-defined]
            "results": [
                {"name": r.name, "status": r.status, "message": r.message}
                for r in report.results  # type: ignore[attr-defined]
            ],
        }
        print(json.dumps(payload, indent=2))
    else:
        if report.dry_run:  # type: ignore[attr-defined]
            verb = "dry-run (would apply)"
        elif report.skipped:  # type: ignore[attr-defined]
            verb = "skipped (already active)"
        else:
            verb = "applied"
        print(
            f"Pigmint {verb} {report.theme_name} ({report.palette.mode}, "  # type: ignore[attr-defined]
            f"accent {report.palette.accent}, fg/bg {report.palette.fg_bg_contrast:.1f}:1)"  # type: ignore[attr-defined]
        )
        for r in report.results:  # type: ignore[attr-defined]
            tag = {"applied": "OK", "skipped": "SKIP", "failed": "ERR"}[r.status]
            print(f"  [{tag:<4}] {r.name:<13} {r.message}")
    return 0 if report.ok else 1  # type: ignore[attr-defined]


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pigmint",
        description="Dynamic wallpaper-to-system theme generator for Linux Mint Cinnamon",
    )
    parser.add_argument("--version", action="version", version=f"pigmint {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    # apply
    p_apply = sub.add_parser("apply", help="Extract colors from wallpaper and theme Linux Mint")
    p_apply.add_argument("wallpaper", help="Path to wallpaper image")
    p_apply.add_argument("--mode", choices=("auto", "dark", "light"), default=None)
    p_apply.add_argument("--extract", choices=EXTRACT_MODES, default=None)
    p_apply.add_argument("--tint", type=float, default=None, help="Surface tint strength 0.0..1.0")
    p_apply.add_argument("--saturation", type=float, default=None, help="Chroma scale 0.2..1.8")
    p_apply.add_argument("--hue-shift", type=float, default=None, help="Hue rotation in degrees (-180..180)")
    p_apply.add_argument("--accent", default=None, help="Override accent hex color (e.g. #ff6633)")
    p_apply.add_argument(
        "--icon-base",
        default=None,
        help="Base icon theme family: auto, Mint-Y, Mint-L, Mint-X, or installed theme name",
    )
    p_apply.add_argument("--no-wallpaper", action="store_true", help="Do not modify desktop picture-uri")
    p_apply.add_argument("--only", nargs="+", choices=tuple(DEFAULT_TARGETS.keys()), help="Only run named targets")
    p_apply.add_argument("--skip", nargs="+", choices=tuple(DEFAULT_TARGETS.keys()), help="Skip named targets")
    p_apply.add_argument("--dry-run", action="store_true", help="Preview changes without writing")
    p_apply.add_argument("--json", action="store_true", help="Print JSON summary")

    # next / random
    for cmd_name, cmd_help in (
        ("next", "Cycle to the next wallpaper and apply its theme"),
        ("random", "Pick a random wallpaper different from current and apply its theme"),
    ):
        p_cyc = sub.add_parser(cmd_name, help=cmd_help)
        p_cyc.add_argument("--mode", choices=("auto", "dark", "light"), default=None)
        p_cyc.add_argument("--extract", choices=EXTRACT_MODES, default=None)
        p_cyc.add_argument("--tint", type=float, default=None, help="Surface tint strength 0.0..1.0")
        p_cyc.add_argument("--saturation", type=float, default=None, help="Chroma scale 0.2..1.8")
        p_cyc.add_argument("--hue-shift", type=float, default=None, help="Hue rotation in degrees (-180..180)")
        p_cyc.add_argument("--accent", default=None, help="Override accent hex color (e.g. #ff6633)")
        p_cyc.add_argument(
            "--icon-base",
            default=None,
            help="Base icon theme family: auto, Mint-Y, Mint-L, Mint-X, or installed theme name",
        )
        p_cyc.add_argument("--dry-run", action="store_true", help="Preview changes without writing")
        p_cyc.add_argument("--json", action="store_true", help="Print JSON summary")

    # import-omarchy
    p_imp = sub.add_parser("import-omarchy", help="Import an upstream Omarchy theme directory or colors.toml")
    p_imp.add_argument("path", help="Path to Omarchy theme directory or colors.toml file")
    p_imp.add_argument("--no-wallpaper", action="store_true", help="Do not modify desktop picture-uri")
    p_imp.add_argument("--dry-run", action="store_true", help="Preview changes without writing")
    p_imp.add_argument("--json", action="store_true", help="Print JSON summary")

    # watch
    p_watch = sub.add_parser("watch", help="Watch Cinnamon wallpaper changes and auto-apply")
    p_watch.add_argument("--debounce", type=int, default=None, help="Debounce delay in ms")

    # gui
    sub.add_parser("gui", help="Launch the Pigmint GTK3 desktop studio")

    # preview
    p_prev = sub.add_parser("preview", help="Preview extracted palette swatches without modifying system")
    p_prev.add_argument("wallpaper", help="Path to wallpaper image")
    p_prev.add_argument("--mode", choices=("auto", "dark", "light"), default=None)
    p_prev.add_argument("--extract", choices=EXTRACT_MODES, default=None)
    p_prev.add_argument("--tint", type=float, default=None)
    p_prev.add_argument("--saturation", type=float, default=None)
    p_prev.add_argument("--hue-shift", type=float, default=None, help="Hue rotation in degrees (-180..180)")
    p_prev.add_argument("--accent", default=None)
    p_prev.add_argument("--json", action="store_true")

    # status / doctor
    p_status = sub.add_parser("status", help="Show active Pigmint state and target paths")
    p_status.add_argument("--json", action="store_true")

    p_doctor = sub.add_parser("doctor", help="Check Mint desktop environment, helper status, and detected apps")
    p_doctor.add_argument("--json", action="store_true", help="Print diagnostics as JSON")

    # modes
    sub.add_parser("modes", help="List available extraction modes")

    # history / undo
    p_history = sub.add_parser("history", help="Show recent applied wallpaper themes")
    p_history.add_argument("--json", action="store_true", help="Print history as JSON")
    sub.add_parser("undo", help="Revert to the previously applied theme")

    # save / load / delete / list
    p_save = sub.add_parser("save", help="Save active theme under a custom name")
    p_save.add_argument("name")
    p_load = sub.add_parser("load", help="Re-apply a saved theme")
    p_load.add_argument("name")
    p_del = sub.add_parser("delete", help="Delete a saved theme")
    p_del.add_argument("name")
    p_list = sub.add_parser("list", help="List saved themes")
    p_list.add_argument("--json", action="store_true", help="Print saved theme names as JSON")

    # reset
    sub.add_parser("reset", help="Restore original Mint theme/settings captured before Pigmint ran")

    # export
    p_exp = sub.add_parser("export", help="Export Omarchy-compatible colors.toml & palette.json to a directory")
    p_exp.add_argument("wallpaper", help="Path to wallpaper image")
    p_exp.add_argument("--out", required=True, help="Output directory")
    p_exp.add_argument("--mode", choices=("auto", "dark", "light"), default=None)
    p_exp.add_argument("--extract", choices=EXTRACT_MODES, default=None)
    p_exp.add_argument("--tint", type=float, default=None)
    p_exp.add_argument("--saturation", type=float, default=None)
    p_exp.add_argument("--hue-shift", type=float, default=None, help="Hue rotation in degrees (-180..180)")
    p_exp.add_argument("--accent", default=None, help="Override accent hex color (e.g. #ff6633)")

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        return _run(args)
    except (ValueError, FileNotFoundError, RuntimeError, OSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


def _run(args: argparse.Namespace) -> int:
    paths = PigmintPaths.from_env()
    config = PigmintConfig.load(paths.config_file)
    engine = PigmintEngine(paths=paths, config=config)

    if args.command == "modes":
        descriptions = {
            "auto": "Perceptual OKLab dominant accent balanced with wallpaper mood",
            "vibrant": "Boosted chroma focal accent for bold, high-energy themes",
            "pastel": "Soft, airy chroma tuned for gentle low-glare themes",
            "muted": "Subtle desaturated accent for calm, minimalist desktops",
            "material": "Material-style balanced chroma and clean surface elevation",
            "monochrome": "Ultra-low chroma tonal harmony around a single hue",
            "analogous": "Accent paired with +-32 deg neighbor hues",
            "complementary": "Accent paired with 180 deg opposite hue",
            "triadic": "Accent paired with 120 deg / 240 deg triadic hues",
        }
        for m in EXTRACT_MODES:
            print(f"{m:<14} {descriptions.get(m, '')}")
        return 0

    if args.command == "preview":
        tint = _validate_range("--tint", args.tint, 0.0, 1.0)
        saturation = _validate_range("--saturation", args.saturation, 0.2, 1.8)
        hue_shift = _validate_range("--hue-shift", args.hue_shift, -180.0, 180.0)
        pal = engine.extract(
            args.wallpaper,
            mode=args.mode,
            extract_mode=args.extract,
            surface_tint=tint,
            saturation=saturation,
            hue_shift=hue_shift,
            accent_override=args.accent,
        )
        if args.json:
            print(pal.to_json(), end="")
        else:
            _print_palette_preview(pal)
        return 0

    if args.command == "apply":
        tint = _validate_range("--tint", args.tint, 0.0, 1.0)
        saturation = _validate_range("--saturation", args.saturation, 0.2, 1.8)
        hue_shift = _validate_range("--hue-shift", args.hue_shift, -180.0, 180.0)
        report = engine.apply(
            wallpaper=args.wallpaper,
            mode=args.mode,
            extract_mode=args.extract,
            surface_tint=tint,
            saturation=saturation,
            hue_shift=hue_shift,
            accent_override=args.accent,
            icon_base=args.icon_base,
            set_wallpaper=not args.no_wallpaper,
            only_targets=args.only,
            skip_targets=args.skip,
            dry_run=args.dry_run,
        )
        return _print_apply_report(report, args.json)

    if args.command in ("next", "random"):
        tint = _validate_range("--tint", args.tint, 0.0, 1.0)
        saturation = _validate_range("--saturation", args.saturation, 0.2, 1.8)
        hue_shift = _validate_range("--hue-shift", args.hue_shift, -180.0, 180.0)
        report = engine.cycle_wallpaper(
            random_pick=(args.command == "random"),
            mode=args.mode,
            extract_mode=args.extract,
            surface_tint=tint,
            saturation=saturation,
            hue_shift=hue_shift,
            accent_override=args.accent,
            icon_base=args.icon_base,
            dry_run=args.dry_run,
        )
        return _print_apply_report(report, args.json)

    if args.command == "import-omarchy":
        report = engine.import_omarchy(
            args.path,
            set_wallpaper=not args.no_wallpaper,
            dry_run=args.dry_run,
        )
        return _print_apply_report(report, args.json)

    if args.command == "watch":
        debounce = args.debounce if args.debounce is not None else config.watch_debounce_ms
        return WallpaperWatcher(engine, debounce_ms=debounce).run()

    if args.command == "gui":
        from pigmint.gui import main as gui_main

        return gui_main()

    if args.command == "doctor":
        from pigmint.doctor import format_doctor_report, run_doctor

        report = run_doctor(paths)
        if args.json:
            print(json.dumps(report, indent=2))
        else:
            print(format_doctor_report(report))
        return 0 if report["ok"] else 1

    if args.command == "status":
        state = load_state(paths)
        if args.json:
            print(json.dumps(state, indent=2))
        else:
            print(f"Active theme : {state.get('active_theme_name') or 'none'}")
            print(f"Active icons : {state.get('active_icon_theme_name') or 'none'}")
            print(f"Wallpaper    : {state.get('wallpaper') or 'none'}")
            print(f"Mode         : {state.get('mode') or '-'} ({state.get('extract_mode') or '-'})")
            print(f"Accent       : {state.get('accent') or '-'}")
            if state.get("last_apply_ok") is False:
                raw_failed = state.get("failed_targets")
                failed = ", ".join(str(name) for name in raw_failed) if isinstance(raw_failed, list) else ""
                print(f"Last apply   : FAILED ({failed or 'unknown target'})")
            print(f"State dir    : {paths.current_dir}")
        return 0

    if args.command == "history":
        hist = engine.get_history()
        if args.json:
            print(json.dumps(hist, indent=2))
            return 0
        if not hist:
            print("No history recorded yet.")
            return 0
        for idx, item in enumerate(hist, start=1):
            print(
                f"{idx:>2}. {item.get('applied_at', '')} | {item.get('mode', '?'):<5} | "
                f"{item.get('accent', '')} | {item.get('wallpaper', '')}"
            )
        return 0

    if args.command == "undo":
        if len(engine.get_history()) < 2:
            print("Nothing to undo (need at least 2 history entries).", file=sys.stderr)
            return 1
        report = engine.undo()
        if report is None:
            print("Cannot undo: the previous wallpaper file no longer exists.", file=sys.stderr)
            return 1
        print(f"Reverted to {report.palette.wallpaper} ({report.palette.accent})")
        return 0 if report.ok else 1

    if args.command == "save":
        dest = engine.save_theme(args.name)
        print(f"Saved active theme to {dest}")
        return 0

    if args.command == "load":
        report = engine.load_theme(args.name)
        for r in report.results:
            tag = {"applied": "OK", "skipped": "SKIP", "failed": "ERR"}[r.status]
            print(f"  [{tag:<4}] {r.name:<13} {r.message}")
        status = "ok" if report.ok else "completed with failures"
        print(f"Loaded saved theme '{args.name}' ({report.theme_name}) - {status}")
        return 0 if report.ok else 1

    if args.command == "delete":
        if not engine.delete_theme(args.name):
            print(f"Error: saved theme '{args.name}' not found.", file=sys.stderr)
            return 1
        print(f"Deleted saved theme '{args.name}'")
        return 0

    if args.command == "list":
        saved = engine.list_saved_themes()
        if args.json:
            print(json.dumps(saved, indent=2))
            return 0
        if not saved:
            print("No saved themes yet.")
        else:
            for name in saved:
                print(name)
        return 0

    if args.command == "reset":
        res = engine.reset()
        failures = res.get("restore_failures") or []
        print(
            f"Reset complete: restored {len(res['restored_keys'])} setting(s), "
            f"cleaned {len(res['cleaned_files'])} file(s)."
        )
        if failures:
            print(
                f"Warning: failed to restore {len(failures)} setting(s) ({', '.join(failures)}); "
                "backup.json was preserved so you can re-run `pigmint reset` inside your desktop session.",
                file=sys.stderr,
            )
            return 1
        return 0

    if args.command == "export":
        tint = _validate_range("--tint", args.tint, 0.0, 1.0)
        saturation = _validate_range("--saturation", args.saturation, 0.2, 1.8)
        hue_shift = _validate_range("--hue-shift", args.hue_shift, -180.0, 180.0)
        out_dir = Path(args.out).expanduser().resolve()
        out_dir.mkdir(parents=True, exist_ok=True)
        pal = engine.extract(
            args.wallpaper,
            mode=args.mode,
            extract_mode=args.extract,
            surface_tint=tint,
            saturation=saturation,
            hue_shift=hue_shift,
            accent_override=args.accent,
        )
        colors_text = render_named_template("colors.toml.tpl", pal, paths.user_templates_dir)
        (out_dir / "colors.toml").write_text(colors_text, encoding="utf-8")
        (out_dir / "palette.json").write_text(pal.to_json(), encoding="utf-8")
        print(f"Exported colors.toml and palette.json to {out_dir}")
        return 0

    return 1
