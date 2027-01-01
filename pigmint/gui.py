"""Native GTK3 studio GUI for Pigmint (Aether-inspired live theme designer for Linux Mint)."""

from __future__ import annotations

import inspect
import math
import os
import random
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from pigmint.config import DEFAULT_TARGETS, PigmintConfig
from pigmint.engine import PigmintEngine
from pigmint.oklab import hex_to_rgb
from pigmint.palette import EXTRACT_MODES, Palette
from pigmint.state import PigmintPaths, load_state
from pigmint import watcher as _watcher_mod
from pigmint.watcher import is_watcher_running

_start_watcher_background = getattr(_watcher_mod, "start_watcher_background", None)
_stop_watcher = getattr(_watcher_mod, "stop_watcher", None)
_set_watcher_autostart = getattr(_watcher_mod, "set_watcher_autostart", None)

try:
    import gi

    gi.require_version("Gtk", "3.0")
    gi.require_version("Gdk", "3.0")
    gi.require_version("GdkPixbuf", "2.0")
    gi.require_version("Pango", "1.0")
    from gi.repository import Gdk, GdkPixbuf, GLib, Gtk, Pango
except (ImportError, ValueError) as exc:  # pragma: no cover - verified inside Mint container
    Gdk = None  # type: ignore[assignment]
    GdkPixbuf = None  # type: ignore[assignment]
    GLib = None  # type: ignore[assignment]
    Gtk = None  # type: ignore[assignment]
    Pango = None  # type: ignore[assignment]
    _GTK_IMPORT_ERROR: Optional[Exception] = exc
else:
    _GTK_IMPORT_ERROR = None


_SWATCH_SPECS: Tuple[Tuple[str, str], ...] = (
    ("Accent", "accent"),
    ("Secondary", "secondary"),
    ("Bg", "background"),
    ("Panel", "panel_bg"),
    ("Fg", "foreground"),
    ("Folder", "folder_body"),
    ("Red", "red"),
    ("Green", "green"),
    ("Yellow", "yellow"),
    ("Blue", "blue"),
    ("Magenta", "magenta"),
    ("Cyan", "cyan"),
)

_TARGET_LABELS: Dict[str, str] = {
    "wallpaper": "Desktop Wallpaper",
    "cinnamon_gtk": "Cinnamon & GTK",
    "icons": "Folder Icons",
    "xed": "Xed Editor",
    "terminals": "Ghostty / Terms",
    "firefox": "Firefox",
    "chromium": "Helium / Chrome",
    "vscode": "VS Code",
    "apps": "btop / Qt / Zed",
    "t3code": "T3 Code",
    "antigravity": "Antigravity",
}

_TUNING_HELP_ENTRIES: Tuple[Tuple[str, str], ...] = (
    (
        "Mode",
        "Choose Dark or Light surfaces, or Auto to match the wallpaper's brightness.",
    ),
    (
        "Extract",
        "Strategy for picking primary, secondary, and tertiary accents from your wallpaper (e.g., Vibrant = punchy, Pastel = soft, Triadic = 3-way color harmony).",
    ),
    (
        "Tint",
        "How strongly window backgrounds, panels, and cards absorb the wallpaper's color (0% = neutral charcoal/paper, 100% = rich colored surfaces).",
    ),
    (
        "Saturation",
        "Color intensity multiplier for accents, folders, and terminal colors (left = calmer/desaturated, 1.00× = natural, right = bolder/more vivid).",
    ),
    (
        "Hue Shift",
        "Rotates the whole palette around the color wheel without changing brightness (e.g., nudge orange toward red or gold, blue toward teal or violet).",
    ),
    (
        "Accent Override",
        "Pin an exact accent color instead of the auto-extracted one (or right-click any swatch below).",
    ),
)


_THEME_PLACEHOLDER = "Saved Themes…"
_DEFAULT_ICON_BASES: Tuple[str, ...] = ("Mint-Y", "Mint-L", "Mint-X")
_PREVIEW_MODES: Tuple[Tuple[str, str], ...] = (
    ("all", "All"),
    ("wallpaper", "Wallpaper"),
    ("files", "Files"),
    ("terminal", "Terminal"),
    ("browser", "Browser"),
)


def _get_icon_bases(home: Path) -> List[str]:
    """Return available Linux Mint icon families, falling back gracefully."""
    raw: Any = None
    try:
        from pigmint.targets import icons as icons_mod

        discover_fn = getattr(icons_mod, "discover_icon_bases", None)
        if callable(discover_fn):
            raw = discover_fn(system_icons_dir=Path("/usr/share/icons"), home=home)
    except Exception:
        raw = None

    bases: List[str] = []
    seen: set[str] = {"auto"}
    candidates = raw if isinstance(raw, (list, tuple)) and raw else _DEFAULT_ICON_BASES
    for item in candidates:
        name = str(item).strip()
        if not name:
            continue
        key = name.lower()
        if key in seen:
            continue
        seen.add(key)
        bases.append(name)
    return bases or list(_DEFAULT_ICON_BASES)


def _supports_kwarg(fn: Any, name: str) -> bool:
    try:
        return name in inspect.signature(fn).parameters
    except Exception:
        return False


def _set_accessible_label(widget: Any, name: str, description: Optional[str] = None) -> None:
    try:
        accessible = widget.get_accessible()
        accessible.set_name(name)
        if description:
            accessible.set_description(description)
    except Exception:
        pass


def _format_hue_shift(value: float) -> str:
    rounded = int(round(value))
    return f"{rounded:+d}°"


def _clamp_hue_shift(raw: Any) -> float:
    try:
        return max(-180.0, min(180.0, float(raw)))
    except (TypeError, ValueError):
        return 0.0


_WALLPAPER_EXTS = {".jpg", ".jpeg", ".png", ".webp"}


def _discover_wallpapers(
    home: Path, config: Optional[PigmintConfig] = None
) -> List[Path]:
    found: List[Path] = []
    seen: set[Path] = set()
    cap = 80

    def _add(cand: Path) -> bool:
        if not cand.is_file() or cand.suffix.lower() not in _WALLPAPER_EXTS:
            return False
        try:
            resolved = cand.resolve()
        except Exception:
            resolved = cand
        if resolved in seen:
            return False
        seen.add(resolved)
        found.append(cand)
        return len(found) >= cap

    # 1. Explicitly added wallpaper images (in order)
    if config is not None:
        for raw in getattr(config, "extra_wallpapers", []) or []:
            try:
                cand = Path(str(raw)).expanduser()
            except Exception:
                continue
            if _add(cand):
                return found

    # 2. Directories to walk in priority order
    search_dirs: List[Path] = []
    if config is not None:
        for raw_dir in getattr(config, "wallpaper_dirs", []) or []:
            try:
                search_dirs.append(Path(str(raw_dir)).expanduser())
            except Exception:
                continue
    search_dirs.extend(
        [
            home / "Pictures" / "Wallpapers",
            home / "Pictures",
            Path("/usr/share/backgrounds"),
        ]
    )
    for base in search_dirs:
        if not base.is_dir():
            continue
        for root, _, files in os.walk(base):
            for fname in sorted(files):
                if Path(fname).suffix.lower() in _WALLPAPER_EXTS:
                    if _add(Path(root) / fname):
                        return found
    return found


def _resolve_icon_path() -> Optional[Path]:
    candidates = [
        Path(__file__).resolve().parent / "assets" / "pigmint.svg",
        Path(__file__).resolve().parent.parent / "favicon.svg",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def _hex_to_rgb_float(hex_color: str) -> Tuple[float, float, float]:
    try:
        r, g, b = hex_to_rgb(hex_color)
        return r / 255.0, g / 255.0, b / 255.0
    except Exception:
        return 0.5, 0.5, 0.5


def _mix_hex(hex_a: str, hex_b: str, t: float) -> str:
    t = max(0.0, min(1.0, t))
    ra, ga, ba = _hex_to_rgb_float(hex_a)
    rb, gb, bb = _hex_to_rgb_float(hex_b)
    r = int(round((ra * (1.0 - t) + rb * t) * 255.0))
    g = int(round((ga * (1.0 - t) + gb * t) * 255.0))
    b = int(round((ba * (1.0 - t) + bb * t) * 255.0))
    return f"#{max(0, min(255, r)):02x}{max(0, min(255, g)):02x}{max(0, min(255, b)):02x}"


def _contrast_grade(ratio: float) -> str:
    if ratio >= 7.0:
        return "AAA"
    if ratio >= 4.5:
        return "AA"
    return "LOW"


def _paths_equal(a: Optional[Path], b: Optional[Path]) -> bool:
    if a is None or b is None:
        return False
    try:
        return a.resolve() == b.resolve()
    except Exception:
        return a == b


def _wallpaper_matches_query(path: Path, query: str) -> bool:
    """Match all whitespace-separated search terms against the wallpaper path."""
    terms = query.casefold().split()
    if not terms:
        return True
    haystack = str(path).casefold()
    return all(term in haystack for term in terms)


def _rounded_rect_path(
    cr: Any, x: float, y: float, width: float, height: float, radius: float
) -> None:
    if width <= 0 or height <= 0:
        return
    r = max(0.0, min(radius, width / 2.0, height / 2.0))
    cr.new_sub_path()
    if r <= 0.01:
        cr.rectangle(x, y, width, height)
        return
    cr.arc(x + width - r, y + r, r, -math.pi / 2.0, 0.0)
    cr.arc(x + width - r, y + height - r, r, 0.0, math.pi / 2.0)
    cr.arc(x + r, y + height - r, r, math.pi / 2.0, math.pi)
    cr.arc(x + r, y + r, r, math.pi, 3.0 * math.pi / 2.0)
    cr.close_path()


def _build_swatch_css(palette: Palette) -> str:
    """Build scoped Pigmint CSS. Native GTK switch/check/radio assets are never touched."""
    return f"""
    .pigmint-window {{
        background-color: {palette.window_bg};
        color: {palette.foreground};
    }}
    .pigmint-window combobox button {{
        background-image: none;
        background-color: {palette.card_bg};
        color: {palette.foreground};
        border: 1px solid {palette.border};
        padding: 2px 8px;
    }}
    .pigmint-window entry,
    .pigmint-window entry.search {{
        background-image: none;
        background-color: {palette.view_bg};
        color: {palette.foreground};
        border: 1px solid {palette.border};
        border-radius: 7px;
        caret-color: {palette.accent};
        box-shadow: none;
    }}
    .pigmint-window entry:focus,
    .pigmint-window entry.search:focus {{
        border-color: {palette.accent};
        box-shadow: 0 0 0 1px {palette.accent_active};
    }}
    .pigmint-window entry selection {{
        background-color: {palette.accent};
        color: {palette.on_accent};
    }}
    .pigmint-window scale highlight {{
        background-image: none;
        background-color: {palette.accent};
    }}
    .pigmint-header {{
        background-color: {palette.header_bg};
        color: {palette.foreground};
        border: 1px solid {palette.border};
        border-radius: 12px;
        padding: 5px 10px;
    }}
    .pigmint-title {{
        color: {palette.foreground};
        font-size: 1.3em;
        font-weight: bold;
    }}
    .pigmint-subtitle {{
        color: {palette.dark_foreground};
        font-size: 0.9em;
    }}
    .pigmint-card {{
        background-color: {palette.card_bg};
        border: 1px solid {palette.border};
        border-radius: 10px;
        padding: 5px 8px;
    }}
    .pigmint-section-title {{
        color: {palette.foreground};
        font-weight: bold;
        font-size: 0.95em;
    }}
    .pigmint-accent-btn {{
        background-image: none;
        background-color: {palette.accent};
        color: {palette.on_accent};
        border: 1px solid {palette.accent_active};
        border-radius: 8px;
        padding: 5px 14px;
        font-weight: bold;
        box-shadow: none;
        text-shadow: none;
    }}
    .pigmint-accent-btn:hover {{
        background-image: none;
        background-color: {palette.accent_hover};
        color: {palette.on_accent};
    }}
    .pigmint-accent-btn:disabled {{
        opacity: 0.55;
    }}
    .pigmint-secondary-btn {{
        background-image: none;
        background-color: {palette.panel_bg};
        color: {palette.foreground};
        border: 1px solid {palette.border};
        border-radius: 8px;
        padding: 5px 12px;
        box-shadow: none;
        text-shadow: none;
    }}
    .pigmint-secondary-btn:hover {{
        background-image: none;
        background-color: {palette.card_bg};
        border-color: {palette.accent};
    }}
    .pigmint-compact-btn {{
        background-image: none;
        background-color: {palette.panel_bg};
        color: {palette.foreground};
        border: 1px solid {palette.border};
        border-radius: 7px;
        padding: 3px 10px;
        font-size: 0.9em;
        min-height: 0;
        box-shadow: none;
        text-shadow: none;
    }}
    .pigmint-compact-btn:hover {{
        background-image: none;
        background-color: {palette.card_bg};
        border-color: {palette.accent};
    }}
    .pigmint-compact-btn:disabled {{
        opacity: 0.5;
    }}
    .pigmint-accent-btn:focus,
    .pigmint-secondary-btn:focus,
    .pigmint-compact-btn:focus,
    .pigmint-seg-btn:focus,
    .pigmint-swatch-pill:focus,
    .pigmint-thumb:focus {{
        border-color: {palette.accent};
        box-shadow: 0 0 0 2px {palette.accent_active};
    }}
    window.pigmint-window .pigmint-seg-btn,
    window.pigmint-window button.pigmint-seg-btn {{
        background-image: none;
        background-color: {palette.panel_bg};
        color: {palette.foreground};
        padding: 5px 10px;
        font-weight: bold;
        box-shadow: none;
        text-shadow: none;
    }}
    window.pigmint-window .pigmint-seg-btn:hover,
    window.pigmint-window button.pigmint-seg-btn:hover {{
        background-image: none;
        background-color: {palette.card_bg};
        color: {palette.foreground};
    }}
    window.pigmint-window .pigmint-seg-btn:checked,
    window.pigmint-window button.pigmint-seg-btn:checked,
    window.pigmint-window .linked > button.pigmint-seg-btn:checked {{
        background-image: none;
        background-color: {palette.accent};
        color: {palette.on_accent};
        border-color: {palette.accent_active};
        font-weight: bold;
    }}
    window.pigmint-window .pigmint-seg-btn:checked:hover,
    window.pigmint-window button.pigmint-seg-btn:checked:hover,
    window.pigmint-window .linked > button.pigmint-seg-btn:checked:hover {{
        background-image: none;
        background-color: {palette.accent_hover};
        color: {palette.on_accent};
    }}
    .pigmint-preview-tab {{
        padding: 2px 7px;
        font-size: 0.82em;
        min-height: 0;
    }}
    .pigmint-swatch-pill {{
        background-image: none;
        background-color: {palette.panel_bg};
        border: 1px solid {palette.border};
        border-radius: 8px;
        padding: 3px 4px;
        min-height: 0;
        box-shadow: none;
        text-shadow: none;
    }}
    .pigmint-swatch-pill:hover {{
        background-image: none;
        background-color: {palette.card_bg};
        border-color: {palette.accent};
    }}
    .pigmint-swatch-label {{
        color: {palette.muted};
        font-size: 0.8em;
    }}
    .pigmint-swatch-hex {{
        color: {palette.foreground};
        font-family: monospace;
        font-size: 0.8em;
    }}
    .pigmint-badge {{
        background-color: {palette.panel_bg};
        color: {palette.foreground};
        border: 1px solid {palette.border};
        border-radius: 12px;
        padding: 1px 7px;
        font-weight: bold;
        font-size: 0.82em;
    }}
    .pigmint-badge-mode {{
        background-color: {palette.accent};
        color: {palette.on_accent};
        border-color: {palette.accent_active};
    }}
    .pigmint-thumb {{
        background-color: transparent;
        background-image: none;
        border: 2px solid transparent;
        border-radius: 9px;
        padding: 2px;
        min-height: 0;
        min-width: 0;
        box-shadow: none;
        text-shadow: none;
    }}
    .pigmint-thumb:hover {{
        border-color: {palette.border};
    }}
    .pigmint-thumb-active {{
        border-color: {palette.accent};
        background-color: {palette.panel_bg};
    }}
    .pigmint-thumb-tile {{
        padding: 3px;
    }}
    .pigmint-thumb-tile:hover {{
        border-color: {palette.border};
    }}
    .pigmint-thumb-tile.pigmint-thumb-active,
    .pigmint-thumb-tile.pigmint-thumb-active:hover {{
        border-color: {palette.accent};
        background-color: {palette.panel_bg};
    }}
    .pigmint-thumb-label {{
        color: {palette.muted};
        font-size: 0.8em;
    }}
    .pigmint-status-bar {{
        background-color: {palette.header_bg};
        border: 1px solid {palette.border};
        border-radius: 10px;
        padding: 4px 10px;
    }}
    .pigmint-status-label {{
        color: {palette.foreground};
    }}
    .pigmint-spinner {{
        color: {palette.accent};
    }}
    .pigmint-popover {{
        background-color: {palette.dialog_bg};
        color: {palette.foreground};
        border: 1px solid {palette.border};
        border-radius: 10px;
    }}
    .pigmint-popover-title {{
        color: {palette.accent};
        font-weight: bold;
        font-size: 1.0em;
    }}
    .pigmint-popover-item {{
        color: {palette.foreground};
        font-size: 0.88em;
    }}
    .pigmint-popover-dial {{
        color: {palette.foreground};
        font-weight: bold;
        font-size: 0.88em;
    }}
    .pigmint-popover-tip {{
        color: {palette.muted};
        font-size: 0.84em;
    }}
    """


def _create_swatch_css_provider(palette: Palette) -> "Gtk.CssProvider":
    """Create a scoped CSS provider for the current palette."""
    provider = Gtk.CssProvider()
    provider.load_from_data(_build_swatch_css(palette).encode("utf-8"))
    return provider


class PigmintWindow:
    """GTK3 main window for wallpaper preview, palette tuning, and one-click desktop theming."""

    def __init__(self, initial_wallpaper: Optional[Path] = None) -> None:
        self.paths = PigmintPaths.from_env()
        self.config = PigmintConfig.load(self.paths.config_file)
        self.engine = PigmintEngine(paths=self.paths, config=self.config)
        self.palette: Optional[Palette] = None
        self.current_wallpaper: Optional[Path] = initial_wallpaper
        self._watch_proc: Optional[subprocess.Popen[str]] = None
        self._watch_guard = False
        self._watch_busy = False
        self._css_provider: Optional[Gtk.CssProvider] = None
        self._preview_pixbuf: Optional[GdkPixbuf.Pixbuf] = None
        self._gallery_tiles: List[Tuple[Path, Gtk.Button]] = []
        self._active_tile: Optional[Gtk.Button] = None
        self._swatch_states: List[Dict[str, Any]] = []
        self._icon_path: Optional[Path] = None
        self._busy = False
        self._destroyed = False
        self._recompute_timer_id: Optional[int] = None
        self._extract_gen = 0
        self._extract_lock = threading.Lock()
        self._extract_pending: Optional[Dict[str, Any]] = None
        self._extract_worker_running = False
        self._accent_guard = False
        self._param_guard = False
        self._theme_combo_guard = False
        self._preview_mode = "all"
        self._preview_mode_buttons: Dict[str, Gtk.RadioButton] = {}
        self._tuning_help_popover: Optional[Gtk.Popover] = None

        state = load_state(self.paths)
        if self.current_wallpaper is None:
            if state.get("wallpaper") and Path(str(state["wallpaper"])).is_file():
                self.current_wallpaper = Path(str(state["wallpaper"]))
            else:
                discovered = _discover_wallpapers(self.paths.home, self.config)
                if discovered:
                    self.current_wallpaper = discovered[0]

        self.window = Gtk.Window(title="Pigmint — Linux Mint Wallpaper Theme Studio")
        self.window.set_default_size(1080, 700)
        self.window.set_size_request(880, 600)
        self.window.set_border_width(8)
        self.window.get_style_context().add_class("pigmint-window")
        self.window.connect("delete-event", self._on_delete_event)
        self.window.connect("destroy", self._on_destroy)
        self.window.connect("key-press-event", self._on_key_press)
        self._apply_window_icon()

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        outer.set_vexpand(True)
        self.window.add(outer)

        # Top bar: crisp dedicated Pigmint icon + title + subtitle
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        header.get_style_context().add_class("pigmint-header")
        outer.pack_start(header, False, False, 0)

        header_icon = Gtk.Image()
        header_icon.set_size_request(28, 28)
        header_icon.set_valign(Gtk.Align.CENTER)
        if self._icon_path is not None:
            try:
                header_pb = GdkPixbuf.Pixbuf.new_from_file_at_scale(
                    str(self._icon_path), 56, 56, True
                )
                header_icon.set_from_pixbuf(header_pb)
                header_icon.set_pixel_size(28)
            except Exception:
                try:
                    header_pb = GdkPixbuf.Pixbuf.new_from_file_at_scale(
                        str(self._icon_path), 28, 28, True
                    )
                    header_icon.set_from_pixbuf(header_pb)
                except Exception:
                    pass
        header.pack_start(header_icon, False, False, 0)

        title_label = Gtk.Label(label="Pigmint")
        title_label.get_style_context().add_class("pigmint-title")
        title_label.set_xalign(0.0)
        header.pack_start(title_label, False, False, 0)

        subtitle_label = Gtk.Label(label="Wallpaper Theme Studio · Linux Mint Cinnamon")
        subtitle_label.get_style_context().add_class("pigmint-subtitle")
        subtitle_label.set_valign(Gtk.Align.CENTER)
        subtitle_label.set_ellipsize(Pango.EllipsizeMode.END)
        header.pack_start(subtitle_label, False, False, 0)

        # Compact saved-themes / blueprints controls on the right side of header
        themes_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        themes_bar.set_valign(Gtk.Align.CENTER)
        self.theme_combo = Gtk.ComboBoxText()
        self.theme_combo.set_size_request(150, -1)
        self.theme_combo.set_valign(Gtk.Align.CENTER)
        self.theme_combo.set_tooltip_text("Select a saved theme to apply it system-wide")
        _set_accessible_label(self.theme_combo, "Saved themes", "Selecting a theme applies it system-wide")
        self.theme_combo.connect("changed", self._on_theme_combo_changed)
        themes_bar.pack_start(self.theme_combo, False, False, 0)

        self.save_theme_btn = Gtk.Button(label="Save")
        self.save_theme_btn.get_style_context().add_class("pigmint-compact-btn")
        self.save_theme_btn.set_valign(Gtk.Align.CENTER)
        self.save_theme_btn.set_tooltip_text("Apply the current theme and save its blueprint (Ctrl+S)")
        self.save_theme_btn.connect("clicked", self._on_save_theme_clicked)
        themes_bar.pack_start(self.save_theme_btn, False, False, 0)

        self.delete_theme_btn = Gtk.Button(label="Delete")
        self.delete_theme_btn.get_style_context().add_class("pigmint-compact-btn")
        self.delete_theme_btn.set_valign(Gtk.Align.CENTER)
        self.delete_theme_btn.set_tooltip_text("Delete selected saved theme")
        self.delete_theme_btn.set_sensitive(False)
        self.delete_theme_btn.connect("clicked", self._on_delete_theme_clicked)
        themes_bar.pack_start(self.delete_theme_btn, False, False, 0)

        self.import_theme_btn = Gtk.Button(label="Import…")
        self.import_theme_btn.get_style_context().add_class("pigmint-compact-btn")
        self.import_theme_btn.set_valign(Gtk.Align.CENTER)
        self.import_theme_btn.set_tooltip_text(
            "Import and apply an Omarchy colors.toml (Ctrl+I)"
        )
        self.import_theme_btn.connect("clicked", self._on_import_omarchy_clicked)
        themes_bar.pack_start(self.import_theme_btn, False, False, 0)
        header.pack_end(themes_bar, False, False, 0)

        content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        content.set_vexpand(True)
        outer.pack_start(content, True, True, 0)

        # ------------------------------------------------------------------
        # LEFT STAGE (hero live preview, compact filmstrip, extracted palette)
        # ------------------------------------------------------------------
        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        left.set_hexpand(True)
        left.set_vexpand(True)
        content.pack_start(left, True, True, 0)

        # 1. Hero Live Preview Card (expands to fill all remaining space)
        preview_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        preview_card.get_style_context().add_class("pigmint-card")
        preview_card.set_hexpand(True)
        preview_card.set_vexpand(True)

        preview_topbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        preview_topbar.set_hexpand(True)

        preview_tabs = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        preview_tabs.set_homogeneous(True)
        preview_tabs.set_valign(Gtk.Align.CENTER)
        preview_tabs.get_style_context().add_class("linked")
        first_preview_rb: Optional[Gtk.RadioButton] = None
        for mode_key, mode_label in _PREVIEW_MODES:
            rb = Gtk.RadioButton.new_with_label_from_widget(first_preview_rb, mode_label)
            if first_preview_rb is None:
                first_preview_rb = rb
            rb.set_mode(False)
            rb.get_style_context().add_class("pigmint-seg-btn")
            rb.get_style_context().add_class("pigmint-preview-tab")
            rb.set_size_request(-1, 22)
            if mode_key == self._preview_mode:
                rb.set_active(True)
            rb.connect("toggled", self._on_preview_mode_toggled, mode_key)
            self._preview_mode_buttons[mode_key] = rb
            preview_tabs.pack_start(rb, True, True, 0)
        preview_topbar.pack_start(preview_tabs, False, False, 0)

        self.path_label = Gtk.Label(label="No wallpaper selected")
        self.path_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.path_label.set_max_width_chars(28)
        self.path_label.set_single_line_mode(True)
        self.path_label.set_xalign(1.0)
        self.path_label.set_hexpand(True)
        self.path_label.set_valign(Gtk.Align.CENTER)
        self.path_label.get_style_context().add_class("pigmint-subtitle")
        preview_topbar.pack_start(self.path_label, True, True, 0)

        picker_btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        picker_btns.set_valign(Gtk.Align.CENTER)
        self.choose_btn = Gtk.Button(label="Choose…")
        self.choose_btn.get_style_context().add_class("pigmint-compact-btn")
        self.choose_btn.set_valign(Gtk.Align.CENTER)
        self.choose_btn.set_tooltip_text("Choose a wallpaper image (Ctrl+O)")
        self.choose_btn.connect("clicked", self._on_choose_wallpaper)
        picker_btns.pack_start(self.choose_btn, False, False, 0)

        self.shuffle_btn = Gtk.Button(label="Shuffle")
        self.shuffle_btn.get_style_context().add_class("pigmint-compact-btn")
        self.shuffle_btn.set_valign(Gtk.Align.CENTER)
        self.shuffle_btn.set_tooltip_text("Pick a random wallpaper (Ctrl+R)")
        self.shuffle_btn.connect("clicked", self._on_shuffle_wallpaper)
        picker_btns.pack_start(self.shuffle_btn, False, False, 0)
        preview_topbar.pack_end(picker_btns, False, False, 0)
        preview_card.pack_start(preview_topbar, False, False, 0)

        self.preview_area = Gtk.DrawingArea()
        self.preview_area.set_size_request(480, 240)
        self.preview_area.set_hexpand(True)
        self.preview_area.set_vexpand(True)
        self.preview_area.connect("draw", self._on_draw_preview)
        _set_accessible_label(
            self.preview_area,
            "Live theme preview",
            "Visual preview of the selected wallpaper and generated palette",
        )
        preview_card.pack_start(self.preview_area, True, True, 0)
        left.pack_start(preview_card, True, True, 0)

        # 2. Compact Horizontal Wallpapers Filmstrip Card (zero vertical void)
        gallery_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        gallery_card.get_style_context().add_class("pigmint-card")
        gallery_card.set_hexpand(True)
        gallery_card.set_vexpand(False)

        gallery_header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        gallery_header.set_hexpand(True)

        gallery_title_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
        gallery_title_box.set_valign(Gtk.Align.CENTER)
        gallery_title = Gtk.Label(label="Wallpapers")
        gallery_title.set_xalign(0.0)
        gallery_title.set_valign(Gtk.Align.CENTER)
        gallery_title.get_style_context().add_class("pigmint-section-title")
        gallery_title_box.pack_start(gallery_title, False, False, 0)

        self.gallery_count_label = Gtk.Label(label="")
        self.gallery_count_label.set_xalign(0.0)
        self.gallery_count_label.set_valign(Gtk.Align.CENTER)
        self.gallery_count_label.get_style_context().add_class("pigmint-subtitle")
        gallery_title_box.pack_start(self.gallery_count_label, False, False, 0)
        gallery_header.pack_start(gallery_title_box, False, False, 0)

        self.gallery_search = Gtk.SearchEntry()
        self.gallery_search.set_placeholder_text("Filter…")
        self.gallery_search.set_width_chars(13)
        self.gallery_search.set_max_width_chars(20)
        self.gallery_search.set_valign(Gtk.Align.CENTER)
        self.gallery_search.set_tooltip_text("Filter wallpapers by name or folder (Ctrl+F)")
        _set_accessible_label(self.gallery_search, "Filter wallpapers")
        self.gallery_search.connect("search-changed", self._on_gallery_search_changed)
        gallery_header.pack_start(self.gallery_search, False, False, 0)

        gallery_actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        gallery_actions.set_valign(Gtk.Align.CENTER)

        self.add_wallpapers_btn = Gtk.Button(label="+ Add Images…")
        self.add_wallpapers_btn.get_style_context().add_class("pigmint-compact-btn")
        self.add_wallpapers_btn.set_valign(Gtk.Align.CENTER)
        self.add_wallpapers_btn.set_tooltip_text(
            "Add one or more wallpaper images to your Pigmint gallery"
        )
        self.add_wallpapers_btn.connect("clicked", self._on_add_wallpapers_clicked)
        gallery_actions.pack_start(self.add_wallpapers_btn, False, False, 0)

        self.add_folder_btn = Gtk.Button(label="+ Folder…")
        self.add_folder_btn.get_style_context().add_class("pigmint-compact-btn")
        self.add_folder_btn.set_valign(Gtk.Align.CENTER)
        self.add_folder_btn.set_tooltip_text(
            "Add a folder of wallpapers to your Pigmint gallery"
        )
        self.add_folder_btn.connect("clicked", self._on_add_folder_clicked)
        gallery_actions.pack_start(self.add_folder_btn, False, False, 0)

        gallery_header.pack_end(gallery_actions, False, False, 0)
        gallery_card.pack_start(gallery_header, False, False, 0)

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
        scroll.set_shadow_type(Gtk.ShadowType.NONE)
        scroll.set_hexpand(True)
        scroll.set_vexpand(False)
        try:
            scroll.set_propagate_natural_height(True)
        except Exception:
            pass
        self.gallery_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.gallery_box.set_valign(Gtk.Align.CENTER)
        self.gallery_box.set_hexpand(False)
        scroll.add(self.gallery_box)
        gallery_card.pack_start(scroll, False, False, 0)
        left.pack_start(gallery_card, False, False, 0)

        # 3. Compact Extracted Palette Card (header + badges inline, 2x6 swatches)
        palette_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        palette_card.get_style_context().add_class("pigmint-card")
        palette_card.set_hexpand(True)
        palette_card.set_vexpand(False)

        palette_header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        palette_title = Gtk.Label(label="Extracted Palette")
        palette_title.set_xalign(0.0)
        palette_title.set_valign(Gtk.Align.CENTER)
        palette_title.get_style_context().add_class("pigmint-section-title")
        palette_header.pack_start(palette_title, False, False, 0)

        contrast_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        contrast_row.set_valign(Gtk.Align.CENTER)
        self.mode_badge = Gtk.Label(label="—")
        self.mode_badge.get_style_context().add_class("pigmint-badge")
        self.mode_badge.get_style_context().add_class("pigmint-badge-mode")
        self.mode_badge.set_width_chars(5)
        self.mode_badge.set_size_request(-1, 20)
        self.mode_badge.set_xalign(0.5)
        self.mode_badge.set_valign(Gtk.Align.CENTER)

        self.body_badge = Gtk.Label(label="Body —")
        self.body_badge.get_style_context().add_class("pigmint-badge")
        self.body_badge.set_width_chars(16)
        self.body_badge.set_size_request(-1, 20)
        self.body_badge.set_xalign(0.5)
        self.body_badge.set_valign(Gtk.Align.CENTER)

        self.accent_badge = Gtk.Label(label="Accent —")
        self.accent_badge.get_style_context().add_class("pigmint-badge")
        self.accent_badge.set_width_chars(16)
        self.accent_badge.set_size_request(-1, 20)
        self.accent_badge.set_xalign(0.5)
        self.accent_badge.set_valign(Gtk.Align.CENTER)

        contrast_row.pack_start(self.mode_badge, False, False, 0)
        contrast_row.pack_start(self.body_badge, False, False, 0)
        contrast_row.pack_start(self.accent_badge, False, False, 0)
        palette_header.pack_end(contrast_row, False, False, 0)
        palette_card.pack_start(palette_header, False, False, 0)

        self.swatch_grid = Gtk.Grid(column_spacing=5, row_spacing=4)
        self.swatch_grid.set_column_homogeneous(True)
        self.swatch_grid.set_row_homogeneous(True)
        self.swatch_grid.set_hexpand(True)
        for i, (label, _attr) in enumerate(_SWATCH_SPECS):
            btn = Gtk.Button()
            btn.get_style_context().add_class("flat")
            btn.get_style_context().add_class("pigmint-swatch-pill")
            btn.set_sensitive(False)
            btn.set_hexpand(True)
            btn.set_tooltip_text(
                f"{label} (#000000) — Left-click: copy • Right-click: set accent"
            )
            btn.add_events(Gdk.EventMask.BUTTON_PRESS_MASK)
            inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
            da = Gtk.DrawingArea()
            da.set_size_request(-1, 15)
            da.set_hexpand(True)
            da.set_valign(Gtk.Align.CENTER)
            swatch_state: Dict[str, Any] = {
                "hex": "#000000",
                "label": label,
                "btn": btn,
                "name_lbl": None,
                "hex_lbl": None,
                "area": da,
            }
            self._swatch_states.append(swatch_state)
            da.connect("draw", self._draw_swatch, i)
            inner.pack_start(da, False, True, 0)

            name_lbl = Gtk.Label(label=label)
            name_lbl.set_xalign(0.5)
            name_lbl.set_ellipsize(Pango.EllipsizeMode.END)
            name_lbl.set_max_width_chars(10)
            name_lbl.get_style_context().add_class("pigmint-swatch-label")
            inner.pack_start(name_lbl, False, False, 0)

            hex_lbl = Gtk.Label(label="#000000")
            hex_lbl.set_xalign(0.5)
            hex_lbl.set_width_chars(7)
            hex_lbl.set_max_width_chars(7)
            hex_lbl.set_ellipsize(Pango.EllipsizeMode.END)
            hex_lbl.get_style_context().add_class("pigmint-swatch-hex")
            inner.pack_start(hex_lbl, False, False, 0)

            swatch_state["name_lbl"] = name_lbl
            swatch_state["hex_lbl"] = hex_lbl
            btn.add(inner)
            btn.connect("clicked", self._on_swatch_clicked, i)
            btn.connect("button-press-event", self._on_swatch_button_press, i)
            self.swatch_grid.attach(btn, i % 6, i // 6, 1, 1)
        palette_card.pack_start(self.swatch_grid, False, False, 0)
        left.pack_start(palette_card, False, False, 0)

        # ------------------------------------------------------------------
        # RIGHT SIDEBAR (fixed 340px: tuning card, system targets card)
        # ------------------------------------------------------------------
        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        right.set_size_request(320, -1)
        right.set_hexpand(False)
        right.set_vexpand(True)
        content.pack_start(right, False, False, 0)

        # 1. Tuning card
        controls_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        controls_card.get_style_context().add_class("pigmint-card")
        controls_card.set_vexpand(False)
        right.pack_start(controls_card, False, False, 0)

        tuning_header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        tuning_title = Gtk.Label(label="Palette Tuning")
        tuning_title.set_xalign(0.0)
        tuning_title.set_valign(Gtk.Align.CENTER)
        tuning_title.get_style_context().add_class("pigmint-section-title")
        tuning_header.pack_start(tuning_title, False, False, 0)

        tuning_actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        tuning_actions.set_valign(Gtk.Align.CENTER)

        self.tuning_help_btn = Gtk.Button(label="?")
        self.tuning_help_btn.get_style_context().add_class("pigmint-compact-btn")
        self.tuning_help_btn.set_valign(Gtk.Align.CENTER)
        self.tuning_help_btn.set_tooltip_text("What each palette tuning dial does")
        _set_accessible_label(self.tuning_help_btn, "Palette tuning help")
        self.tuning_help_btn.connect("clicked", self._on_tuning_help_clicked)
        tuning_actions.pack_start(self.tuning_help_btn, False, False, 0)

        self.reset_tuning_btn = Gtk.Button(label="Defaults")
        self.reset_tuning_btn.get_style_context().add_class("pigmint-compact-btn")
        self.reset_tuning_btn.set_valign(Gtk.Align.CENTER)
        self.reset_tuning_btn.set_tooltip_text("Reset all tuning dials to defaults")
        self.reset_tuning_btn.connect("clicked", self._on_reset_tuning_clicked)
        tuning_actions.pack_start(self.reset_tuning_btn, False, False, 0)

        tuning_header.pack_end(tuning_actions, False, False, 0)
        controls_card.pack_start(tuning_header, False, False, 0)

        grid = Gtk.Grid(column_spacing=8, row_spacing=6)
        grid.set_hexpand(True)
        controls_card.pack_start(grid, False, False, 0)

        help_by_name = dict(_TUNING_HELP_ENTRIES)

        def _form_label(text: str, tooltip: Optional[str] = None) -> "Gtk.Label":
            lbl = Gtk.Label(label=text)
            lbl.set_xalign(0.0)
            lbl.set_size_request(76, -1)
            lbl.set_valign(Gtk.Align.CENTER)
            if tooltip:
                lbl.set_tooltip_text(tooltip)
            return lbl

        # Appearance mode: linked segmented toggle buttons
        mode_tip = help_by_name["Mode"]
        grid.attach(_form_label("Mode:", mode_tip), 0, 0, 1, 1)
        mode_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        mode_box.set_homogeneous(True)
        mode_box.set_hexpand(True)
        mode_box.set_tooltip_text(mode_tip)
        mode_box.get_style_context().add_class("linked")
        self.rb_auto = Gtk.RadioButton.new_with_label_from_widget(None, "Auto")
        self.rb_dark = Gtk.RadioButton.new_with_label_from_widget(self.rb_auto, "Dark")
        self.rb_light = Gtk.RadioButton.new_with_label_from_widget(self.rb_auto, "Light")
        for val, rb in (("auto", self.rb_auto), ("dark", self.rb_dark), ("light", self.rb_light)):
            rb.set_mode(False)
            rb.get_style_context().add_class("pigmint-seg-btn")
            rb.set_hexpand(True)
            rb.set_tooltip_text(mode_tip)
            if self.config.mode == val:
                rb.set_active(True)
        for _val, rb in (("auto", self.rb_auto), ("dark", self.rb_dark), ("light", self.rb_light)):
            rb.connect("toggled", self._on_param_changed)
            mode_box.pack_start(rb, True, True, 0)
        grid.attach(mode_box, 1, 0, 1, 1)

        # Extraction mode
        extract_tip = help_by_name["Extract"]
        grid.attach(_form_label("Extract:", extract_tip), 0, 1, 1, 1)
        self.extract_combo = Gtk.ComboBoxText()
        for idx, em in enumerate(EXTRACT_MODES):
            self.extract_combo.append_text(em)
            if em == self.config.extract_mode:
                self.extract_combo.set_active(idx)
        self.extract_combo.set_hexpand(True)
        self.extract_combo.set_tooltip_text(extract_tip)
        self.extract_combo.connect("changed", self._on_param_changed)
        grid.attach(self.extract_combo, 1, 1, 1, 1)

        # Surface tint
        tint_tip = help_by_name["Tint"]
        grid.attach(_form_label("Tint:", tint_tip), 0, 2, 1, 1)
        self.tint_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0.0, 1.0, 0.05)
        self.tint_scale.set_draw_value(False)
        self.tint_scale.set_value(self.config.surface_tint)
        self.tint_scale.set_hexpand(True)
        self.tint_scale.set_size_request(-1, 22)
        self.tint_scale.set_tooltip_text(tint_tip)
        self.tint_readout = Gtk.Label(label=f"{int(round(self.config.surface_tint * 100))}%")
        self.tint_readout.set_width_chars(5)
        self.tint_readout.set_xalign(1.0)
        self.tint_readout.set_valign(Gtk.Align.CENTER)
        self.tint_readout.set_tooltip_text(tint_tip)
        self.tint_scale.connect("value-changed", self._on_tint_changed)
        tint_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        tint_row.pack_start(self.tint_scale, True, True, 0)
        tint_row.pack_start(self.tint_readout, False, False, 0)
        grid.attach(tint_row, 1, 2, 1, 1)

        # Saturation
        sat_tip = help_by_name["Saturation"]
        grid.attach(_form_label("Sat:", sat_tip), 0, 3, 1, 1)
        self.sat_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0.2, 1.8, 0.05)
        self.sat_scale.set_draw_value(False)
        self.sat_scale.set_value(self.config.saturation)
        self.sat_scale.set_hexpand(True)
        self.sat_scale.set_size_request(-1, 22)
        self.sat_scale.set_tooltip_text(sat_tip)
        self.sat_readout = Gtk.Label(label=f"{self.config.saturation:.2f}×")
        self.sat_readout.set_width_chars(5)
        self.sat_readout.set_xalign(1.0)
        self.sat_readout.set_valign(Gtk.Align.CENTER)
        self.sat_readout.set_tooltip_text(sat_tip)
        self.sat_scale.connect("value-changed", self._on_sat_changed)
        sat_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        sat_row.pack_start(self.sat_scale, True, True, 0)
        sat_row.pack_start(self.sat_readout, False, False, 0)
        grid.attach(sat_row, 1, 3, 1, 1)

        # Hue Shift
        hue_tip = help_by_name["Hue Shift"]
        grid.attach(_form_label("Hue:", hue_tip), 0, 4, 1, 1)
        init_hue = _clamp_hue_shift(getattr(self.config, "hue_shift", 0.0))
        self.hue_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, -180.0, 180.0, 5.0)
        self.hue_scale.set_draw_value(False)
        self.hue_scale.set_value(init_hue)
        self.hue_scale.set_hexpand(True)
        self.hue_scale.set_size_request(-1, 22)
        self.hue_scale.set_tooltip_text(hue_tip)
        self.hue_readout = Gtk.Label(label=_format_hue_shift(init_hue))
        self.hue_readout.set_width_chars(5)
        self.hue_readout.set_xalign(1.0)
        self.hue_readout.set_valign(Gtk.Align.CENTER)
        self.hue_readout.set_tooltip_text(hue_tip)
        self.hue_scale.connect("value-changed", self._on_hue_changed)
        hue_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        hue_row.pack_start(self.hue_scale, True, True, 0)
        hue_row.pack_start(self.hue_readout, False, False, 0)
        grid.attach(hue_row, 1, 4, 1, 1)

        # Accent override
        accent_tip = help_by_name["Accent Override"]
        grid.attach(_form_label("Accent:", accent_tip), 0, 5, 1, 1)
        acc_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.override_check = Gtk.CheckButton(label="Custom")
        self.override_check.set_tooltip_text(accent_tip)
        self.accent_btn = Gtk.ColorButton()
        self.accent_btn.set_valign(Gtk.Align.CENTER)
        self.accent_btn.set_tooltip_text(accent_tip)
        try:
            self.accent_btn.set_rgba(Gdk.RGBA(0.22, 0.74, 0.97, 1.0))
        except Exception:
            pass
        raw_override = state.get("accent_override")
        if isinstance(raw_override, str) and raw_override.strip():
            if self._set_accent_button_hex(raw_override.strip()):
                self.override_check.set_active(True)
        elif isinstance(state.get("accent"), str) and str(state.get("accent")).strip():
            self._set_accent_button_hex(str(state.get("accent")).strip())
        self.override_check.connect("toggled", self._on_override_toggled)
        self.accent_btn.connect("color-set", self._on_accent_color_set)
        self.accent_btn.set_sensitive(self.override_check.get_active())
        acc_box.pack_start(self.override_check, False, False, 0)
        acc_box.pack_start(self.accent_btn, False, False, 0)
        grid.attach(acc_box, 1, 5, 1, 1)

        # 2. System Targets card (vexpand=True balances right sidebar with left stage)
        targets_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        targets_card.get_style_context().add_class("pigmint-card")
        targets_card.set_vexpand(True)
        right.pack_start(targets_card, True, True, 0)

        targets_header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        targets_title = Gtk.Label(label="System Targets")
        targets_title.set_xalign(0.0)
        targets_title.set_valign(Gtk.Align.CENTER)
        targets_title.get_style_context().add_class("pigmint-section-title")
        targets_header.pack_start(targets_title, False, False, 0)

        icon_base_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
        icon_base_box.set_valign(Gtk.Align.CENTER)
        icon_base_lbl = Gtk.Label(label="Icons:")
        icon_base_lbl.get_style_context().add_class("pigmint-subtitle")
        icon_base_lbl.set_valign(Gtk.Align.CENTER)
        icon_base_box.pack_start(icon_base_lbl, False, False, 0)

        self.icon_base_combo = Gtk.ComboBoxText()
        self.icon_base_combo.set_size_request(108, -1)
        self.icon_base_combo.set_valign(Gtk.Align.CENTER)
        self.icon_base_combo.set_tooltip_text(
            "Select which Linux Mint icon family Pigmint recolors"
        )
        self._icon_base_values: List[str] = ["auto"]
        self.icon_base_combo.append_text("Auto")
        for base in _get_icon_bases(self.paths.home):
            self._icon_base_values.append(base)
            self.icon_base_combo.append_text(base)
        self._select_icon_base(getattr(self.config, "icon_base", "auto"))
        icon_base_box.pack_start(self.icon_base_combo, False, False, 0)
        targets_header.pack_end(icon_base_box, False, False, 0)
        targets_card.pack_start(targets_header, False, False, 0)

        targets_grid = Gtk.Grid(column_spacing=6, row_spacing=6)
        targets_grid.set_column_homogeneous(True)
        targets_grid.set_row_homogeneous(True)
        targets_grid.set_hexpand(True)
        targets_grid.set_valign(Gtk.Align.START)
        self.target_checks: Dict[str, Gtk.CheckButton] = {}
        for i, key in enumerate(DEFAULT_TARGETS.keys()):
            cb = Gtk.CheckButton(label=_TARGET_LABELS.get(key, key))
            cb.set_active(self.config.targets.get(key, True))
            if key == "icons":
                cb.connect("toggled", self._on_icons_target_toggled)
            self.target_checks[key] = cb
            targets_grid.attach(cb, i % 2, i // 2, 1, 1)
        targets_card.pack_start(targets_grid, False, False, 0)
        self._update_icon_base_sensitivity()

        tip_label = Gtk.Label(
            label="Tip: Left-click a swatch to copy hex • Right-click to set accent"
        )
        tip_label.set_xalign(0.0)
        tip_label.set_line_wrap(True)
        tip_label.set_max_width_chars(38)
        tip_label.get_style_context().add_class("pigmint-subtitle")
        targets_card.pack_end(tip_label, False, False, 0)

        # ------------------------------------------------------------------
        # Full-width Bottom Action & Status Bar
        # ------------------------------------------------------------------
        bottom_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        bottom_bar.get_style_context().add_class("pigmint-status-bar")
        bottom_bar.set_size_request(-1, 38)
        outer.pack_end(bottom_bar, False, False, 0)

        watch_tooltip = (
            "Automatically re-theme Linux Mint whenever you change your desktop "
            "wallpaper outside Pigmint (e.g., from Mint Backgrounds or Nemo)."
        )
        watch_lbl = Gtk.Label(label="Auto-Watch Wallpaper")
        watch_lbl.set_valign(Gtk.Align.CENTER)
        watch_lbl.set_tooltip_text(watch_tooltip)
        self.watch_switch = Gtk.Switch()
        self.watch_switch.set_valign(Gtk.Align.CENTER)
        self.watch_switch.set_tooltip_text(watch_tooltip)
        self._external_watcher = is_watcher_running(self.paths)
        if self._external_watcher:
            self.watch_switch.set_active(True)
        self.watch_switch.connect("notify::active", self._on_watch_toggled)
        bottom_bar.pack_start(watch_lbl, False, False, 0)
        bottom_bar.pack_start(self.watch_switch, False, False, 0)

        self.status_label = Gtk.Label(label="Ready")
        self.status_label.set_xalign(0.0)
        self.status_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.status_label.set_single_line_mode(True)
        self.status_label.set_max_width_chars(36)
        self.status_label.set_hexpand(True)
        self.status_label.set_valign(Gtk.Align.CENTER)
        self.status_label.get_style_context().add_class("pigmint-status-label")
        bottom_bar.pack_start(self.status_label, True, True, 0)

        spinner_slot = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        spinner_slot.set_size_request(18, 18)
        spinner_slot.set_valign(Gtk.Align.CENTER)
        self.spinner = Gtk.Spinner()
        self.spinner.set_size_request(16, 16)
        self.spinner.get_style_context().add_class("pigmint-spinner")
        self.spinner.set_no_show_all(True)
        self.spinner.hide()
        spinner_slot.pack_start(self.spinner, True, True, 0)
        bottom_bar.pack_start(spinner_slot, False, False, 0)

        self.apply_btn = Gtk.Button(label="Apply Theme")
        self.apply_btn.get_style_context().add_class("suggested-action")
        self.apply_btn.get_style_context().add_class("pigmint-accent-btn")
        self.apply_btn.set_valign(Gtk.Align.CENTER)
        self.apply_btn.connect("clicked", self._on_apply_clicked)
        bottom_bar.pack_end(self.apply_btn, False, False, 0)

        self.reset_btn = Gtk.Button(label="Restore…")
        self.reset_btn.get_style_context().add_class("pigmint-secondary-btn")
        self.reset_btn.set_tooltip_text("Restore Linux Mint defaults")
        self.reset_btn.set_valign(Gtk.Align.CENTER)
        self.reset_btn.connect("clicked", self._on_reset_clicked)
        bottom_bar.pack_end(self.reset_btn, False, False, 0)

        self.undo_btn = Gtk.Button(label="Undo")
        self.undo_btn.get_style_context().add_class("pigmint-secondary-btn")
        self.undo_btn.set_tooltip_text("Revert to the previous applied theme")
        self.undo_btn.set_valign(Gtk.Align.CENTER)
        self.undo_btn.connect("clicked", self._on_undo_clicked)
        bottom_bar.pack_end(self.undo_btn, False, False, 0)

        self._populate_gallery()
        self._refresh_saved_themes()
        self._update_undo_sensitivity()
        self.accent_btn.set_sensitive(self.override_check.get_active())
        if self.current_wallpaper is not None:
            self._load_wallpaper_preview(self.current_wallpaper)
            self._recompute_palette()

    def _apply_window_icon(self) -> None:
        self._icon_path = _resolve_icon_path()
        if self._icon_path is None:
            return
        try:
            icon_pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(
                str(self._icon_path), 64, 64, True
            )
        except Exception:
            return
        try:
            self.window.set_icon(icon_pixbuf)
        except Exception:
            pass
        try:
            Gtk.Window.set_default_icon(icon_pixbuf)
        except Exception:
            pass

    def _set_status(self, text: str, tooltip: Optional[str] = None) -> None:
        try:
            self.status_label.set_text(text)
            self.status_label.set_tooltip_text(text if tooltip is None else tooltip)
        except Exception:
            pass

    def _update_undo_sensitivity(self) -> None:
        try:
            can_undo = False
            if not self._busy:
                try:
                    can_undo = len(self.engine.get_history()) >= 2
                except Exception:
                    can_undo = False
            self.undo_btn.set_sensitive(can_undo)
        except Exception:
            pass

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        try:
            controls: List[object] = [
                self.apply_btn,
                self.undo_btn,
                self.reset_btn,
                self.choose_btn,
                self.shuffle_btn,
                self.add_wallpapers_btn,
                self.add_folder_btn,
                self.theme_combo,
                self.save_theme_btn,
                self.delete_theme_btn,
                self.import_theme_btn,
                self.reset_tuning_btn,
                self.rb_auto,
                self.rb_dark,
                self.rb_light,
                self.extract_combo,
                self.tint_scale,
                self.sat_scale,
                self.hue_scale,
                self.override_check,
                self.accent_btn,
                self.icon_base_combo,
                self.gallery_box,
            ]
            controls.extend(self.target_checks.values())
            self.watch_switch.set_sensitive(not busy and not self._watch_busy)
            for ctrl in controls:
                try:
                    ctrl.set_sensitive(not busy)  # type: ignore[attr-defined]
                except Exception:
                    pass
            if busy:
                self.spinner.show()
                self.spinner.start()
            else:
                self.accent_btn.set_sensitive(self.override_check.get_active())
                self._update_icon_base_sensitivity()
                self.delete_theme_btn.set_sensitive(
                    self._selected_saved_theme() is not None
                )
                self._update_undo_sensitivity()
                self.spinner.stop()
                self.spinner.hide()
        except Exception:
            pass

    def _selected_icon_base(self) -> str:
        try:
            active = int(self.icon_base_combo.get_active())
            if 0 <= active < len(self._icon_base_values):
                return self._icon_base_values[active]
            text = (self.icon_base_combo.get_active_text() or "").strip()
            if not text or text.lower() == "auto":
                return "auto"
            return text
        except Exception:
            return "auto"

    def _select_icon_base(self, raw: Any) -> None:
        val = str(raw or "auto").strip() or "auto"
        target_key = val.lower()
        for idx, item in enumerate(self._icon_base_values):
            if item.lower() == target_key:
                try:
                    self.icon_base_combo.set_active(idx)
                except Exception:
                    pass
                return
        self._icon_base_values.append(val)
        try:
            self.icon_base_combo.append_text(val)
            self.icon_base_combo.set_active(len(self._icon_base_values) - 1)
        except Exception:
            pass

    def _update_icon_base_sensitivity(self) -> None:
        try:
            icons_cb = self.target_checks.get("icons")
            icons_enabled = icons_cb.get_active() if icons_cb is not None else True
            self.icon_base_combo.set_sensitive(not self._busy and bool(icons_enabled))
        except Exception:
            pass

    def _on_icons_target_toggled(self, _widget: object) -> None:
        self._update_icon_base_sensitivity()

    def _selected_mode(self) -> str:
        if self.rb_dark.get_active():
            return "dark"
        if self.rb_light.get_active():
            return "light"
        return "auto"

    def _selected_accent_override(self) -> Optional[str]:
        if not self.override_check.get_active():
            return None
        rgba = self.accent_btn.get_rgba()
        return f"#{int(rgba.red * 255):02x}{int(rgba.green * 255):02x}{int(rgba.blue * 255):02x}"

    def _set_accent_button_hex(self, hex_color: str) -> bool:
        try:
            r, g, b = hex_to_rgb(hex_color)
            self._accent_guard = True
            try:
                self.accent_btn.set_rgba(Gdk.RGBA(r / 255.0, g / 255.0, b / 255.0, 1.0))
            finally:
                self._accent_guard = False
            return True
        except Exception:
            self._accent_guard = False
            return False

    def _on_override_toggled(self, _widget: object) -> None:
        try:
            self.accent_btn.set_sensitive(
                self.override_check.get_active() and not self._busy
            )
        except Exception:
            pass
        if self._param_guard:
            return
        self._schedule_recompute()

    def _on_accent_color_set(self, _widget: object) -> None:
        if self._accent_guard or self._param_guard:
            return
        self._schedule_recompute()

    def _on_key_press(self, _widget: "Gtk.Widget", event: object) -> bool:
        try:
            state = int(getattr(event, "state", 0))
            keyval = Gdk.keyval_to_lower(int(getattr(event, "keyval", 0)))
            if (
                keyval == Gdk.KEY_Escape
                and self.gallery_search.has_focus()
                and self.gallery_search.get_text()
            ):
                self.gallery_search.set_text("")
                return True
            mods = (
                Gdk.ModifierType.CONTROL_MASK
                | Gdk.ModifierType.MOD1_MASK
                | Gdk.ModifierType.SUPER_MASK
            )
            if (state & mods) != Gdk.ModifierType.CONTROL_MASK:
                return False
            if keyval == Gdk.KEY_f:
                self.gallery_search.grab_focus()
                return True
            if keyval == Gdk.KEY_o:
                if not self._busy:
                    self._on_choose_wallpaper(self.choose_btn)
                return True
            if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
                if not self._busy:
                    self._on_apply_clicked(self.apply_btn)
                return True
            if keyval == Gdk.KEY_z:
                if not self._busy and self.undo_btn.get_sensitive():
                    self._on_undo_clicked(self.undo_btn)
                return True
            if keyval == Gdk.KEY_r:
                if not self._busy:
                    self._on_shuffle_wallpaper(self.shuffle_btn)
                return True
            if keyval == Gdk.KEY_s:
                if not self._busy:
                    self._on_save_theme_clicked(self.save_theme_btn)
                return True
            if keyval == Gdk.KEY_i:
                if not self._busy:
                    self._on_import_omarchy_clicked(self.import_theme_btn)
                return True
        except Exception:
            return False
        return False

    def _update_gallery_count(self) -> None:
        try:
            total = len(self._gallery_tiles)
            query = self.gallery_search.get_text().strip()
            if query:
                visible = sum(
                    _wallpaper_matches_query(wp, query)
                    for wp, _tile in self._gallery_tiles
                )
                self.gallery_count_label.set_text(f"({visible}/{total})")
            else:
                self.gallery_count_label.set_text(f"({total})" if total else "")
        except Exception:
            pass

    def _on_gallery_search_changed(self, _entry: "Gtk.SearchEntry") -> None:
        query = self.gallery_search.get_text().strip()
        for wp, tile in self._gallery_tiles:
            tile.set_visible(_wallpaper_matches_query(wp, query))
        self._update_gallery_count()

    def _persist_extra_wallpapers(self, paths: List[Path]) -> Optional[str]:
        """Persist added images, returning a user-visible error if saving fails."""
        if not hasattr(self.config, "extra_wallpapers"):
            return "This Pigmint version cannot persist extra wallpapers"
        extra = getattr(self.config, "extra_wallpapers", None)
        if not isinstance(extra, list):
            extra = []
            try:
                setattr(self.config, "extra_wallpapers", extra)
            except Exception as exc:
                return str(exc)
        changed = False
        existing_resolved: set[str] = set()
        for item in extra:
            try:
                existing_resolved.add(str(Path(str(item)).expanduser().resolve()))
            except Exception:
                existing_resolved.add(str(item))
        for p in paths:
            try:
                resolved = str(p.expanduser().resolve())
            except Exception:
                resolved = str(p)
            if resolved not in existing_resolved:
                extra.append(resolved)
                existing_resolved.add(resolved)
                changed = True
        if changed:
            try:
                self.config.save(self.paths.config_file)
            except Exception as exc:
                return str(exc)
        return None

    def _populate_gallery(self) -> None:
        self._gallery_tiles.clear()
        self._active_tile = None
        wallpapers = _discover_wallpapers(self.paths.home, self.config)
        if self.current_wallpaper is not None and self.current_wallpaper.is_file():
            if not any(_paths_equal(wp, self.current_wallpaper) for wp in wallpapers):
                wallpapers.insert(0, self.current_wallpaper)
        for wp in wallpapers:
            self._add_gallery_tile(wp)
        self._update_gallery_count()
        if wallpapers:
            threading.Thread(
                target=self._load_gallery_thumbnails,
                args=(list(wallpapers),),
                daemon=True,
            ).start()

    def _add_gallery_tile(self, wp: Path) -> bool:
        if any(_paths_equal(existing, wp) for existing, _tile in self._gallery_tiles):
            return False
        tile = Gtk.Button()
        tile.get_style_context().add_class("flat")
        tile.get_style_context().add_class("pigmint-thumb")
        tile.get_style_context().add_class("pigmint-thumb-tile")
        tile.set_halign(Gtk.Align.START)
        tile.set_valign(Gtk.Align.CENTER)
        tile.set_tooltip_text(f"{wp}\nActivate to preview this wallpaper")
        _set_accessible_label(tile, f"Wallpaper {wp.name}", str(wp))
        tile.connect("clicked", self._on_gallery_tile_activated, wp)

        inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        inner.set_halign(Gtk.Align.CENTER)
        inner._pigmint_path = wp  # type: ignore[attr-defined]
        tile._pigmint_path = wp  # type: ignore[attr-defined]

        da = Gtk.DrawingArea()
        da.set_size_request(102, 62)
        da.set_halign(Gtk.Align.CENTER)
        da.set_valign(Gtk.Align.CENTER)
        da._pigmint_pixbuf = None  # type: ignore[attr-defined]
        da.connect("draw", self._draw_gallery_thumb)
        tile._pigmint_drawing_area = da  # type: ignore[attr-defined]
        inner.pack_start(da, False, False, 0)

        lbl = Gtk.Label(label=wp.name)
        lbl.set_width_chars(13)
        lbl.set_max_width_chars(13)
        lbl.set_ellipsize(Pango.EllipsizeMode.END)
        lbl.set_xalign(0.5)
        lbl.get_style_context().add_class("pigmint-thumb-label")
        inner.pack_start(lbl, False, False, 0)

        tile.add(inner)
        self.gallery_box.pack_start(tile, False, False, 0)
        tile.show_all()
        tile.set_visible(_wallpaper_matches_query(wp, self.gallery_search.get_text()))
        self._gallery_tiles.append((wp, tile))
        self._update_gallery_count()
        return True

    @staticmethod
    def _load_pixbuf_scaled(path: Path, max_w: int, max_h: int) -> Tuple[Optional[object], int, int]:
        """Load a scaled GdkPixbuf with Pillow fallback (handles WebP on Mint without webp-pixbuf-loader)."""
        try:
            pb = GdkPixbuf.Pixbuf.new_from_file_at_scale(str(path), max_w, max_h, True)
            try:
                _fmt, orig_w, orig_h = GdkPixbuf.Pixbuf.get_file_info(str(path))
            except Exception:
                orig_w, orig_h = pb.get_width(), pb.get_height()
            return pb, int(orig_w or pb.get_width()), int(orig_h or pb.get_height())
        except Exception:
            pass
        try:
            from PIL import Image, ImageOps

            with Image.open(path) as im:
                im = ImageOps.exif_transpose(im)
                orig_w, orig_h = im.size
                im.thumbnail((max_w, max_h), getattr(Image, "Resampling", Image).LANCZOS)
                if im.mode not in ("RGB", "RGBA"):
                    im = im.convert("RGB")
                has_alpha = im.mode == "RGBA"
                w, h = im.size
                rowstride = w * (4 if has_alpha else 3)
                raw = GLib.Bytes.new(im.tobytes())
                pb = GdkPixbuf.Pixbuf.new_from_bytes(
                    raw, GdkPixbuf.Colorspace.RGB, has_alpha, 8, w, h, rowstride
                )
                return pb, int(orig_w), int(orig_h)
        except Exception:
            return None, 0, 0

    def _load_gallery_thumbnails(self, wallpapers: List[Path]) -> None:
        for wp in wallpapers:
            pb, _w, _h = self._load_pixbuf_scaled(wp, 204, 124)
            if pb is None:
                continue
            try:
                GLib.idle_add(self._on_gallery_thumb_loaded, wp, pb)
            except Exception:
                return

    def _on_gallery_thumb_loaded(self, wp: Path, pb: object) -> bool:
        if self._destroyed:
            return False
        for existing, tile in self._gallery_tiles:
            if _paths_equal(existing, wp):
                da = getattr(tile, "_pigmint_drawing_area", None)
                if da is not None:
                    da._pigmint_pixbuf = pb  # type: ignore[attr-defined]
                    try:
                        da.queue_draw()
                    except Exception:
                        pass
                break
        return False

    def _select_wallpaper(self, path: Path) -> None:
        self._load_wallpaper_preview(path)
        self._recompute_palette()

    def _load_wallpaper_preview(self, path: Path) -> None:
        self.current_wallpaper = path
        pb, width, height = self._load_pixbuf_scaled(path, 1400, 1400)
        if pb is None:
            pb, width, height = self._load_pixbuf_scaled(path, 700, 400)
        self._preview_pixbuf = pb

        if width and height:
            self.path_label.set_text(f"{path.name} • {int(width)}×{int(height)}")
        else:
            self.path_label.set_text(path.name)
        self.path_label.set_tooltip_text(str(path))
        try:
            self.preview_area.queue_draw()
        except Exception:
            pass
        self._update_active_tile(path)

    def _update_active_tile(self, path: Optional[Path]) -> None:
        try:
            target = path.resolve() if path is not None else None
        except Exception:
            target = path
        active: Optional[Gtk.Button] = None
        for wp, tile in self._gallery_tiles:
            try:
                is_active = target is not None and wp.resolve() == target
            except Exception:
                is_active = False
            ctx = tile.get_style_context()
            if is_active:
                if not ctx.has_class("pigmint-thumb-active"):
                    ctx.add_class("pigmint-thumb-active")
                active = tile
            elif ctx.has_class("pigmint-thumb-active"):
                ctx.remove_class("pigmint-thumb-active")
        self._active_tile = active

    def _on_preview_mode_toggled(self, rb: "Gtk.RadioButton", mode_key: str) -> None:
        if not rb.get_active():
            return
        self._preview_mode = mode_key
        try:
            self.preview_area.queue_draw()
        except Exception:
            pass

    def _preview_color(self, attr: str, fallback: str) -> str:
        if self.palette is not None:
            val = getattr(self.palette, attr, None)
            if isinstance(val, str) and val.startswith("#"):
                return val
        return fallback

    def _set_hex_source(self, cr: object, hex_color: str, alpha: float = 1.0) -> None:
        r, g, b = _hex_to_rgb_float(hex_color)
        cr.set_source_rgba(r, g, b, alpha)  # type: ignore[attr-defined]

    def _draw_cairo_text(
        self,
        cr: object,
        x: float,
        y: float,
        text: str,
        size: float,
        color_hex: str,
        bold: bool = False,
        mono: bool = False,
        max_width: Optional[float] = None,
        alpha: float = 1.0,
    ) -> float:
        cr.select_font_face("monospace" if mono else "sans-serif", 0, 1 if bold else 0)  # type: ignore[attr-defined]
        cr.set_font_size(size)  # type: ignore[attr-defined]
        display = text
        if max_width is not None and max_width > 0:
            ext = cr.text_extents(display)  # type: ignore[attr-defined]
            if ext.width > max_width:
                ellipsis = "…"
                trimmed = display
                while trimmed and cr.text_extents(trimmed + ellipsis).width > max_width:  # type: ignore[attr-defined]
                    trimmed = trimmed[:-1]
                display = (trimmed + ellipsis) if trimmed else ""
        self._set_hex_source(cr, color_hex, alpha)
        cr.move_to(x, y)  # type: ignore[attr-defined]
        cr.show_text(display)  # type: ignore[attr-defined]
        return float(cr.text_extents(display).x_advance)  # type: ignore[attr-defined]

    def _draw_mini_folder(
        self,
        cr: object,
        x: float,
        y: float,
        w: float,
        h: float,
        body_hex: str,
        tab_hex: str,
        sym_hex: Optional[str] = None,
    ) -> None:
        cr.save()  # type: ignore[attr-defined]
        body_r = min(max(3.5, h * 0.14), h * 0.18)
        tab_r = min(max(2.5, h * 0.11), h * 0.14)
        shadow_dy = max(1.0, h * 0.04)
        # Subtle grounding shadow
        _rounded_rect_path(cr, x + 0.5, y + h * 0.20 + shadow_dy, w, h * 0.80, body_r)  # type: ignore[arg-type]
        cr.set_source_rgba(0.0, 0.0, 0.0, 0.18)  # type: ignore[attr-defined]
        cr.fill()  # type: ignore[attr-defined]

        # Back tab (Mint-Y rounded top-left tab)
        tab_w = w * 0.44
        tab_h = h * 0.34
        _rounded_rect_path(cr, x, y, tab_w, tab_h, tab_r)  # type: ignore[arg-type]
        self._set_hex_source(cr, tab_hex)
        cr.fill()  # type: ignore[attr-defined]
        # Back plate bridging tab and body
        _rounded_rect_path(cr, x, y + h * 0.10, w, h * 0.38, tab_r)  # type: ignore[arg-type]
        self._set_hex_source(cr, tab_hex)
        cr.fill()  # type: ignore[attr-defined]

        # Main folder body
        body_y = y + h * 0.20
        body_h = h * 0.80
        _rounded_rect_path(cr, x, body_y, w, body_h, body_r)  # type: ignore[arg-type]
        self._set_hex_source(cr, body_hex)
        cr.fill()  # type: ignore[attr-defined]

        # Crisp top edge highlight
        hl_w = max(0.8, h * 0.03)
        cr.set_source_rgba(1.0, 1.0, 1.0, 0.22)  # type: ignore[attr-defined]
        cr.set_line_width(hl_w)  # type: ignore[attr-defined]
        cr.move_to(x + body_r, body_y + hl_w * 0.75)  # type: ignore[attr-defined]
        cr.line_to(x + w - body_r, body_y + hl_w * 0.75)  # type: ignore[attr-defined]
        cr.stroke()  # type: ignore[attr-defined]

        # Optional centered symbol emblem
        if sym_hex and w >= 20 and h >= 16:
            cx = x + w / 2.0
            cy = body_y + body_h * 0.54
            sym_r = min(w, h) * 0.14
            self._set_hex_source(cr, sym_hex, 0.58)
            cr.arc(cx, cy, sym_r, 0.0, 2.0 * math.pi)  # type: ignore[attr-defined]
            cr.fill()  # type: ignore[attr-defined]
        cr.restore()  # type: ignore[attr-defined]

    def _draw_wallpaper_cover(self, cr: object, width: float, height: float) -> None:
        pb = self._preview_pixbuf
        if pb is not None:
            pw = pb.get_width()
            ph = pb.get_height()
            if pw > 0 and ph > 0:
                cr.save()  # type: ignore[attr-defined]
                scale = max(width / float(pw), height / float(ph))
                dx = (width - pw * scale) / 2.0
                dy = (height - ph * scale) / 2.0
                cr.translate(dx, dy)  # type: ignore[attr-defined]
                cr.scale(scale, scale)  # type: ignore[attr-defined]
                Gdk.cairo_set_source_pixbuf(cr, pb, 0, 0)
                cr.paint()  # type: ignore[attr-defined]
                cr.restore()  # type: ignore[attr-defined]
                return

        # Sleek gradient-like backdrop when no wallpaper pixbuf is loaded yet
        top_hex = self._preview_color("card_bg", "#1f2937")
        bot_hex = self._preview_color("darker_background", "#0f172a")
        accent_hex = self._preview_color("accent", "#38bdf8")
        bands = 16
        band_h = height / float(bands)
        for i in range(bands):
            col = _mix_hex(top_hex, bot_hex, i / float(max(1, bands - 1)))
            self._set_hex_source(cr, col)
            cr.rectangle(0.0, i * band_h, width, band_h + 0.8)  # type: ignore[attr-defined]
            cr.fill()  # type: ignore[attr-defined]
        cr.save()  # type: ignore[attr-defined]
        self._set_hex_source(cr, accent_hex, 0.14)
        cr.arc(width * 0.78, height * 0.25, height * 0.55, 0.0, 2.0 * math.pi)  # type: ignore[attr-defined]
        cr.fill()  # type: ignore[attr-defined]
        cr.restore()  # type: ignore[attr-defined]

    def _draw_preview_all(self, cr: object, width: float, height: float) -> None:
        # Full-bleed native-resolution wallpaper cover first
        self._draw_wallpaper_cover(cr, width, height)

        bg = self._preview_color("background", "#1e1e2e")
        fg = self._preview_color("foreground", "#cdd6f4")
        muted = self._preview_color("muted", "#7f849c")
        accent = self._preview_color("accent", "#38bdf8")
        secondary = self._preview_color("secondary", "#a855f7")
        on_accent = self._preview_color("on_accent", "#ffffff")
        header_bg = self._preview_color("header_bg", "#27273a")
        panel_bg = self._preview_color("panel_bg", "#181825")
        window_bg = self._preview_color("window_bg", "#1e1e2e")
        view_bg = self._preview_color("view_bg", "#181825")
        sidebar_bg = self._preview_color("sidebar_bg", "#1e1e2e")
        card_bg = self._preview_color("card_bg", "#252538")
        border = self._preview_color("border", "#45475a")
        folder_body = self._preview_color("folder_body", accent)
        folder_tab = self._preview_color("folder_tab", _mix_hex(accent, "#000000", 0.18))
        folder_sym = self._preview_color("folder_symbol", on_accent)
        green = self._preview_color("green", "#22c55e")
        blue = self._preview_color("blue", "#3b82f6")
        cyan = self._preview_color("cyan", "#06b6d4")
        yellow = self._preview_color("yellow", "#eab308")
        magenta = self._preview_color("magenta", "#d946ef")
        red = self._preview_color("red", "#ef4444")
        cursor = self._preview_color("cursor", accent)

        # Uniform scale keeps circles perfectly circular & typography distortion-free
        base_w = 348.0
        base_h = 186.0
        base_panel_h = 18.0
        base_stage_h = base_h - base_panel_h
        s_panel = max(0.95, min(width / base_w, height / base_h))
        panel_h = max(20.0, min(38.0, base_panel_h * s_panel))
        stage_h = max(1.0, height - panel_h)
        s = max(0.5, min(width / base_w, stage_h / base_stage_h))
        ox = (width - base_w * s) / 2.0
        oy = (stage_h - base_stage_h * s) / 2.0

        cr.save()  # type: ignore[attr-defined]
        cr.translate(ox, oy)  # type: ignore[attr-defined]
        cr.scale(s, s)  # type: ignore[attr-defined]

        # 1. Nemo Files mini-window (top-left)
        nx, ny, nw, nh = 10.0, 10.0, 156.0, 96.0
        cr.save()  # type: ignore[attr-defined]
        _rounded_rect_path(cr, nx, ny + 2.0, nw, nh, 6.0)  # type: ignore[arg-type]
        cr.set_source_rgba(0.0, 0.0, 0.0, 0.38)  # type: ignore[attr-defined]
        cr.fill()  # type: ignore[attr-defined]
        _rounded_rect_path(cr, nx, ny, nw, nh, 6.0)  # type: ignore[arg-type]
        cr.clip()  # type: ignore[attr-defined]
        self._set_hex_source(cr, view_bg)
        cr.rectangle(nx, ny, nw, nh)  # type: ignore[attr-defined]
        cr.fill()  # type: ignore[attr-defined]
        # Titlebar
        self._set_hex_source(cr, header_bg)
        cr.rectangle(nx, ny, nw, 16.0)  # type: ignore[attr-defined]
        cr.fill()  # type: ignore[attr-defined]
        self._draw_cairo_text(cr, nx + 8.0, ny + 11.0, "Home", 8.0, fg, bold=True)
        self._set_hex_source(cr, accent)
        cr.arc(nx + nw - 9.0, ny + 8.0, 3.0, 0.0, 2.0 * math.pi)  # type: ignore[attr-defined]
        cr.fill()  # type: ignore[attr-defined]
        # Sidebar
        sw = 42.0
        self._set_hex_source(cr, sidebar_bg)
        cr.rectangle(nx, ny + 16.0, sw, nh - 16.0)  # type: ignore[attr-defined]
        cr.fill()  # type: ignore[attr-defined]
        _rounded_rect_path(cr, nx + 4.0, ny + 21.0, sw - 8.0, 9.0, 2.5)  # type: ignore[arg-type]
        self._set_hex_source(cr, accent)
        cr.fill()  # type: ignore[attr-defined]
        for row_i in range(3):
            self._set_hex_source(cr, muted, 0.50)
            _rounded_rect_path(cr, nx + 6.0, ny + 36.0 + row_i * 11.0, sw - 16.0, 3.5, 1.5)  # type: ignore[arg-type]
            cr.fill()  # type: ignore[attr-defined]
        self._set_hex_source(cr, border, 0.75)
        cr.rectangle(nx + sw, ny + 16.0, 0.8, nh - 16.0)  # type: ignore[attr-defined]
        cr.fill()  # type: ignore[attr-defined]
        # 6 mini folders (3x2)
        for idx in range(6):
            col_i = idx % 3
            row_i = idx // 3
            fx = nx + sw + 13.0 + col_i * 33.0
            fy = ny + 25.0 + row_i * 30.0
            if idx == 1:
                _rounded_rect_path(cr, fx - 4.0, fy - 3.0, 30.0, 24.0, 3.5)  # type: ignore[arg-type]
                self._set_hex_source(cr, accent, 0.25)
                cr.fill()  # type: ignore[attr-defined]
                _rounded_rect_path(cr, fx - 3.6, fy - 2.6, 29.2, 23.2, 3.2)  # type: ignore[arg-type]
                self._set_hex_source(cr, accent, 0.85)
                cr.set_line_width(0.8)  # type: ignore[attr-defined]
                cr.stroke()  # type: ignore[attr-defined]
            self._draw_mini_folder(cr, fx, fy, 22.0, 17.0, folder_body, folder_tab, folder_sym)
        cr.restore()  # type: ignore[attr-defined]
        _rounded_rect_path(cr, nx + 0.4, ny + 0.4, nw - 0.8, nh - 0.8, 5.8)  # type: ignore[arg-type]
        self._set_hex_source(cr, border, 0.85)
        cr.set_line_width(0.8)  # type: ignore[attr-defined]
        cr.stroke()  # type: ignore[attr-defined]

        # 2. Helium Browser mini-window (top-right)
        bx, by, bw, bh = 176.0, 14.0, 162.0, 92.0
        cr.save()  # type: ignore[attr-defined]
        _rounded_rect_path(cr, bx, by + 2.0, bw, bh, 6.0)  # type: ignore[arg-type]
        cr.set_source_rgba(0.0, 0.0, 0.0, 0.38)  # type: ignore[attr-defined]
        cr.fill()  # type: ignore[attr-defined]
        _rounded_rect_path(cr, bx, by, bw, bh, 6.0)  # type: ignore[arg-type]
        cr.clip()  # type: ignore[attr-defined]
        self._set_hex_source(cr, window_bg)
        cr.rectangle(bx, by, bw, bh)  # type: ignore[attr-defined]
        cr.fill()  # type: ignore[attr-defined]
        # Tab bar (match calibrated Chromium/Firefox header surface without mixing complementary accent)
        self._set_hex_source(cr, header_bg)
        cr.rectangle(bx, by, bw, 18.0)  # type: ignore[attr-defined]
        cr.fill()  # type: ignore[attr-defined]
        _rounded_rect_path(cr, bx + 5.0, by + 3.5, 62.0, 14.5, 3.5)  # type: ignore[arg-type]
        self._set_hex_source(cr, window_bg)
        cr.fill()  # type: ignore[attr-defined]
        self._set_hex_source(cr, accent)
        cr.arc(bx + 12.0, by + 10.5, 2.3, 0.0, 2.0 * math.pi)  # type: ignore[attr-defined]
        cr.fill()  # type: ignore[attr-defined]
        self._draw_cairo_text(cr, bx + 17.5, by + 13.0, "Pigmint", 7.0, fg, bold=True)
        _rounded_rect_path(cr, bx + 70.0, by + 4.5, 42.0, 11.0, 3.0)  # type: ignore[arg-type]
        self._set_hex_source(cr, card_bg, 0.55)
        cr.fill()  # type: ignore[attr-defined]
        self._set_hex_source(cr, accent)
        cr.arc(bx + bw - 9.0, by + 9.0, 2.8, 0.0, 2.0 * math.pi)  # type: ignore[attr-defined]
        cr.fill()  # type: ignore[attr-defined]
        # Address bar
        self._set_hex_source(cr, panel_bg)
        cr.rectangle(bx, by + 18.0, bw, 14.0)  # type: ignore[attr-defined]
        cr.fill()  # type: ignore[attr-defined]
        _rounded_rect_path(cr, bx + 14.0, by + 20.5, bw - 24.0, 9.0, 4.5)  # type: ignore[arg-type]
        self._set_hex_source(cr, view_bg)
        cr.fill()  # type: ignore[attr-defined]
        _rounded_rect_path(cr, bx + 14.4, by + 20.9, bw - 24.8, 8.2, 4.2)  # type: ignore[arg-type]
        self._set_hex_source(cr, accent, 0.78)
        cr.set_line_width(0.8)  # type: ignore[attr-defined]
        cr.stroke()  # type: ignore[attr-defined]
        self._draw_cairo_text(cr, bx + 21.0, by + 27.3, "pigmint.mint", 5.8, muted, max_width=104.0)
        # Page cards
        for ci in range(2):
            cx = bx + 9.0 + ci * 74.0
            cy = by + 39.0
            _rounded_rect_path(cr, cx, cy, 69.0, 42.0, 4.0)  # type: ignore[arg-type]
            self._set_hex_source(cr, card_bg)
            cr.fill()  # type: ignore[attr-defined]
            _rounded_rect_path(cr, cx + 0.4, cy + 0.4, 68.2, 41.2, 3.8)  # type: ignore[arg-type]
            self._set_hex_source(cr, border, 0.65)
            cr.set_line_width(0.7)  # type: ignore[attr-defined]
            cr.stroke()  # type: ignore[attr-defined]
            self._set_hex_source(cr, fg, 0.72)
            _rounded_rect_path(cr, cx + 6.0, cy + 8.0, 40.0, 3.8, 1.5)  # type: ignore[arg-type]
            cr.fill()  # type: ignore[attr-defined]
            self._set_hex_source(cr, muted, 0.45)
            _rounded_rect_path(cr, cx + 6.0, cy + 16.0, 52.0, 2.8, 1.2)  # type: ignore[arg-type]
            cr.fill()  # type: ignore[attr-defined]
            _rounded_rect_path(cr, cx + 6.0, cy + 26.0, 30.0 if ci == 0 else 24.0, 9.0, 4.0)  # type: ignore[arg-type]
            self._set_hex_source(cr, accent if ci == 0 else secondary)
            cr.fill()  # type: ignore[attr-defined]
        cr.restore()  # type: ignore[attr-defined]
        _rounded_rect_path(cr, bx + 0.4, by + 0.4, bw - 0.8, bh - 0.8, 5.8)  # type: ignore[arg-type]
        self._set_hex_source(cr, border, 0.85)
        cr.set_line_width(0.8)  # type: ignore[attr-defined]
        cr.stroke()  # type: ignore[attr-defined]

        # 3. Ghostty Terminal mini-window (bottom-center overlapping)
        tx, ty, tw, th = 78.0, 74.0, 192.0, 84.0
        cr.save()  # type: ignore[attr-defined]
        _rounded_rect_path(cr, tx, ty + 2.5, tw, th, 6.0)  # type: ignore[arg-type]
        cr.set_source_rgba(0.0, 0.0, 0.0, 0.48)  # type: ignore[attr-defined]
        cr.fill()  # type: ignore[attr-defined]
        _rounded_rect_path(cr, tx, ty, tw, th, 6.0)  # type: ignore[arg-type]
        cr.clip()  # type: ignore[attr-defined]
        self._set_hex_source(cr, bg)
        cr.rectangle(tx, ty, tw, th)  # type: ignore[attr-defined]
        cr.fill()  # type: ignore[attr-defined]
        # Titlebar
        self._set_hex_source(cr, header_bg)
        cr.rectangle(tx, ty, tw, 14.0)  # type: ignore[attr-defined]
        cr.fill()  # type: ignore[attr-defined]
        for di, dcol in enumerate((muted, muted, accent)):
            self._set_hex_source(cr, dcol, 0.65 if di < 2 else 1.0)
            cr.arc(tx + 9.0 + di * 8.0, ty + 7.0, 2.2, 0.0, 2.0 * math.pi)  # type: ignore[attr-defined]
            cr.fill()  # type: ignore[attr-defined]
        self._draw_cairo_text(cr, tx + tw / 2.0 - 18.0, ty + 9.8, "ghostty", 7.0, fg, mono=True, alpha=0.85)
        # Terminal lines
        adv = self._draw_cairo_text(cr, tx + 9.0, ty + 27.0, "❯ ", 7.6, green, bold=True, mono=True)
        adv += self._draw_cairo_text(cr, tx + 9.0 + adv, ty + 27.0, "pigmint ", 7.6, blue, mono=True)
        self._draw_cairo_text(cr, tx + 9.0 + adv, ty + 27.0, "status", 7.6, fg, mono=True)

        self._draw_cairo_text(cr, tx + 9.0, ty + 39.0, "palette  ", 7.1, cyan, mono=True)
        self._draw_cairo_text(cr, tx + 52.0, ty + 39.0, accent, 7.1, accent, bold=True, mono=True)
        self._draw_cairo_text(cr, tx + 9.0, ty + 50.0, "surface  ", 7.1, yellow, mono=True)
        mode_str = self.palette.mode if self.palette is not None else "dark"
        self._draw_cairo_text(cr, tx + 52.0, ty + 50.0, mode_str, 7.1, magenta, mono=True)
        self._draw_cairo_text(cr, tx + 9.0, ty + 61.0, "status   ", 7.1, red, mono=True)
        self._draw_cairo_text(cr, tx + 52.0, ty + 61.0, "ready", 7.1, green, mono=True)

        # 8 tiny ANSI color dots + block cursor
        dot_colors = (red, yellow, green, cyan, blue, magenta, accent, secondary)
        for di, dcol in enumerate(dot_colors):
            self._set_hex_source(cr, dcol)
            cr.arc(tx + 12.5 + di * 10.5, ty + 73.0, 3.0, 0.0, 2.0 * math.pi)  # type: ignore[attr-defined]
            cr.fill()  # type: ignore[attr-defined]
        self._set_hex_source(cr, cursor)
        cr.rectangle(tx + tw - 16.0, ty + 68.5, 5.5, 9.5)  # type: ignore[attr-defined]
        cr.fill()  # type: ignore[attr-defined]
        cr.restore()  # type: ignore[attr-defined]
        _rounded_rect_path(cr, tx + 0.5, ty + 0.5, tw - 1.0, th - 1.0, 5.6)  # type: ignore[arg-type]
        self._set_hex_source(cr, _mix_hex(border, accent, 0.25), 0.92)
        cr.set_line_width(0.9)  # type: ignore[attr-defined]
        cr.stroke()  # type: ignore[attr-defined]
        cr.restore()  # type: ignore[attr-defined]

        # 4. Cinnamon bottom panel (full-bleed width, crisp uniform height)
        ps = panel_h / base_panel_h
        py = height - panel_h
        self._set_hex_source(cr, panel_bg, 0.94)
        cr.rectangle(0.0, py, width, panel_h)  # type: ignore[attr-defined]
        cr.fill()  # type: ignore[attr-defined]
        self._set_hex_source(cr, border, 0.9)
        cr.rectangle(0.0, py, width, max(1.0, ps * 0.8))  # type: ignore[attr-defined]
        cr.fill()  # type: ignore[attr-defined]
        # Mint start dot
        self._set_hex_source(cr, accent)
        cr.arc(12.0 * ps, py + panel_h / 2.0, 4.8 * ps, 0.0, 2.0 * math.pi)  # type: ignore[attr-defined]
        cr.fill()  # type: ignore[attr-defined]
        self._set_hex_source(cr, on_accent)
        cr.arc(12.0 * ps, py + panel_h / 2.0, 1.8 * ps, 0.0, 2.0 * math.pi)  # type: ignore[attr-defined]
        cr.fill()  # type: ignore[attr-defined]
        # 2 window pills
        _rounded_rect_path(cr, 25.0 * ps, py + 3.0 * ps, 52.0 * ps, panel_h - 6.0 * ps, 3.0 * ps)  # type: ignore[arg-type]
        self._set_hex_source(cr, _mix_hex(panel_bg, card_bg, 0.8), 0.95)
        cr.fill()  # type: ignore[attr-defined]
        self._set_hex_source(cr, accent)
        cr.rectangle(27.0 * ps, py + panel_h - 2.4 * ps, 48.0 * ps, 2.0 * ps)  # type: ignore[attr-defined]
        cr.fill()  # type: ignore[attr-defined]
        self._draw_cairo_text(cr, 33.0 * ps, py + 11.8 * ps, "ghostty", 6.6 * ps, fg, bold=True)

        _rounded_rect_path(cr, 81.0 * ps, py + 3.0 * ps, 44.0 * ps, panel_h - 6.0 * ps, 3.0 * ps)  # type: ignore[arg-type]
        self._set_hex_source(cr, card_bg, 0.55)
        cr.fill()  # type: ignore[attr-defined]
        self._draw_cairo_text(cr, 89.0 * ps, py + 11.8 * ps, "Home", 6.6 * ps, muted)
        # Right clock
        clock_text = "12:45"
        cr.select_font_face("sans-serif", 0, 1)  # type: ignore[attr-defined]
        cr.set_font_size(7.8 * ps)  # type: ignore[attr-defined]
        cext = cr.text_extents(clock_text)  # type: ignore[attr-defined]
        self._draw_cairo_text(cr, width - cext.width - 10.0 * ps, py + 12.0 * ps, clock_text, 7.8 * ps, fg, bold=True)

    def _draw_preview_files(self, cr: object, width: float, height: float) -> None:
        fg = self._preview_color("foreground", "#cdd6f4")
        dark_fg = self._preview_color("dark_foreground", "#a6adc8")
        muted = self._preview_color("muted", "#7f849c")
        accent = self._preview_color("accent", "#38bdf8")
        on_accent = self._preview_color("on_accent", "#ffffff")
        header_bg = self._preview_color("header_bg", "#27273a")
        panel_bg = self._preview_color("panel_bg", "#181825")
        view_bg = self._preview_color("view_bg", "#181825")
        sidebar_bg = self._preview_color("sidebar_bg", "#1e1e2e")
        border = self._preview_color("border", "#45475a")
        folder_body = self._preview_color("folder_body", accent)
        folder_tab = self._preview_color("folder_tab", _mix_hex(accent, "#000000", 0.18))
        folder_sym = self._preview_color("folder_symbol", on_accent)

        s = max(0.85, min(width / 348.0, height / 186.0))

        # Full-bleed canvas
        self._set_hex_source(cr, view_bg)
        cr.rectangle(0.0, 0.0, width, height)  # type: ignore[attr-defined]
        cr.fill()  # type: ignore[attr-defined]

        # Headerbar
        hh = 26.0 * s
        self._set_hex_source(cr, header_bg)
        cr.rectangle(0.0, 0.0, width, hh)  # type: ignore[attr-defined]
        cr.fill()  # type: ignore[attr-defined]
        self._set_hex_source(cr, border)
        cr.rectangle(0.0, hh - 1.0, width, 1.0)  # type: ignore[attr-defined]
        cr.fill()  # type: ignore[attr-defined]

        # Nav pills
        for bi, glyph in enumerate(("‹", "›")):
            bx = (10.0 + bi * 21.0) * s
            _rounded_rect_path(cr, bx, 5.0 * s, 18.0 * s, 16.0 * s, 4.0 * s)  # type: ignore[arg-type]
            self._set_hex_source(cr, panel_bg)
            cr.fill()  # type: ignore[attr-defined]
            _rounded_rect_path(cr, bx + 0.5, 5.0 * s + 0.5, 18.0 * s - 1.0, 16.0 * s - 1.0, 3.6 * s)  # type: ignore[arg-type]
            self._set_hex_source(cr, border, 0.8)
            cr.set_line_width(max(0.8, 0.7 * s))  # type: ignore[attr-defined]
            cr.stroke()  # type: ignore[attr-defined]
            self._draw_cairo_text(cr, bx + 6.2 * s, 16.5 * s, glyph, 10.5 * s, fg if bi == 0 else muted, bold=True)

        # Breadcrumb pill
        _rounded_rect_path(cr, 58.0 * s, 5.0 * s, 48.0 * s, 16.0 * s, 4.0 * s)  # type: ignore[arg-type]
        self._set_hex_source(cr, accent)
        cr.fill()  # type: ignore[attr-defined]
        self._draw_cairo_text(cr, 68.5 * s, 15.9 * s, "Home", 8.2 * s, on_accent, bold=True)
        self._draw_cairo_text(cr, 113.0 * s, 15.9 * s, "›  Pictures", 8.0 * s, muted)

        # Window control dots
        self._set_hex_source(cr, muted, 0.5)
        cr.arc(width - 37.0 * s, 13.0 * s, 3.6 * s, 0.0, 2.0 * math.pi)  # type: ignore[attr-defined]
        cr.fill()  # type: ignore[attr-defined]
        cr.arc(width - 25.0 * s, 13.0 * s, 3.6 * s, 0.0, 2.0 * math.pi)  # type: ignore[attr-defined]
        cr.fill()  # type: ignore[attr-defined]
        self._set_hex_source(cr, accent)
        cr.arc(width - 13.0 * s, 13.0 * s, 4.2 * s, 0.0, 2.0 * math.pi)  # type: ignore[attr-defined]
        cr.fill()  # type: ignore[attr-defined]

        # Left sidebar
        sw = min(width * 0.27, max(88.0 * s, width * 0.22))
        sh = 18.0 * s
        body_h = max(1.0, height - hh - sh)
        self._set_hex_source(cr, sidebar_bg)
        cr.rectangle(0.0, hh, sw, body_h)  # type: ignore[attr-defined]
        cr.fill()  # type: ignore[attr-defined]
        self._set_hex_source(cr, border)
        cr.rectangle(sw - 1.0, hh, 1.0, body_h)  # type: ignore[attr-defined]
        cr.fill()  # type: ignore[attr-defined]

        sidebar_items = ("Home", "Desktop", "Documents", "Downloads", "Pictures", "Videos")
        row_step = min(26.0 * s, max(19.0 * s, (body_h - 14.0 * s) / float(len(sidebar_items))))
        for idx, item in enumerate(sidebar_items):
            iy = hh + 8.0 * s + idx * row_step
            if idx == 0:
                _rounded_rect_path(cr, 7.0 * s, iy, sw - 15.0 * s, 17.0 * s, 4.0 * s)  # type: ignore[arg-type]
                self._set_hex_source(cr, accent)
                cr.fill()  # type: ignore[attr-defined]
                self._draw_cairo_text(cr, 16.0 * s, iy + 11.6 * s, item, 8.2 * s, on_accent, bold=True, max_width=sw - 26.0 * s)
            else:
                self._set_hex_source(cr, folder_body if idx == 4 else muted, 0.72)
                cr.arc(14.5 * s, iy + 8.5 * s, 2.2 * s, 0.0, 2.0 * math.pi)  # type: ignore[attr-defined]
                cr.fill()  # type: ignore[attr-defined]
                self._draw_cairo_text(cr, 22.0 * s, iy + 11.6 * s, item, 8.0 * s, fg if idx == 4 else dark_fg, max_width=sw - 28.0 * s)

        # 2x3 folder grid spread evenly across main view pane
        folders = ("Desktop", "Documents", "Downloads", "Music", "Pictures", "Videos")
        pane_w = max(1.0, width - sw - 20.0 * s)
        cell_w = pane_w / 3.0
        row_h = body_h / 2.0
        fw = 34.0 * s
        fh = 27.0 * s
        for idx, fname in enumerate(folders):
            col_i = idx % 3
            row_i = idx // 3
            cx = sw + 10.0 * s + col_i * cell_w + cell_w / 2.0
            fy = hh + row_i * row_h + (row_h - (fh + 16.0 * s)) / 2.0
            if fname == "Pictures":
                hl_w = min(cell_w - 8.0 * s, 74.0 * s)
                hl_h = fh + 26.0 * s
                _rounded_rect_path(cr, cx - hl_w / 2.0, fy - 7.0 * s, hl_w, hl_h, 6.0 * s)  # type: ignore[arg-type]
                self._set_hex_source(cr, accent, 0.22)
                cr.fill()  # type: ignore[attr-defined]
                _rounded_rect_path(cr, cx - hl_w / 2.0 + 0.5, fy - 7.0 * s + 0.5, hl_w - 1.0, hl_h - 1.0, 5.5 * s)  # type: ignore[arg-type]
                self._set_hex_source(cr, accent, 0.88)
                cr.set_line_width(max(1.0, 0.9 * s))  # type: ignore[attr-defined]
                cr.stroke()  # type: ignore[attr-defined]
            self._draw_mini_folder(cr, cx - fw / 2.0, fy, fw, fh, folder_body, folder_tab, folder_sym)
            cr.select_font_face("sans-serif", 0, 1 if fname == "Pictures" else 0)  # type: ignore[attr-defined]
            cr.set_font_size(8.0 * s)  # type: ignore[attr-defined]
            ext = cr.text_extents(fname)  # type: ignore[attr-defined]
            self._draw_cairo_text(
                cr,
                cx - ext.width / 2.0,
                fy + fh + 12.5 * s,
                fname,
                8.0 * s,
                accent if fname == "Pictures" else fg,
                bold=(fname == "Pictures"),
            )

        # Bottom status bar
        sy = height - sh
        self._set_hex_source(cr, panel_bg)
        cr.rectangle(0.0, sy, width, sh)  # type: ignore[attr-defined]
        cr.fill()  # type: ignore[attr-defined]
        self._set_hex_source(cr, border)
        cr.rectangle(0.0, sy, width, 1.0)  # type: ignore[attr-defined]
        cr.fill()  # type: ignore[attr-defined]
        self._draw_cairo_text(cr, 10.0 * s, sy + 12.2 * s, "6 items  •  207 GB free", 7.6 * s, muted)
        # Mini zoom slider
        track_x = width - 64.0 * s
        track_y = sy + sh / 2.0 - 1.2 * s
        _rounded_rect_path(cr, track_x, track_y, 50.0 * s, 2.5 * s, 1.2 * s)  # type: ignore[arg-type]
        self._set_hex_source(cr, border)
        cr.fill()  # type: ignore[attr-defined]
        _rounded_rect_path(cr, track_x, track_y, 30.0 * s, 2.5 * s, 1.2 * s)  # type: ignore[arg-type]
        self._set_hex_source(cr, accent)
        cr.fill()  # type: ignore[attr-defined]
        self._set_hex_source(cr, accent)
        cr.arc(track_x + 30.0 * s, track_y + 1.25 * s, 3.6 * s, 0.0, 2.0 * math.pi)  # type: ignore[attr-defined]
        cr.fill()  # type: ignore[attr-defined]

    def _draw_preview_terminal(self, cr: object, width: float, height: float) -> None:
        bg = self._preview_color("background", "#1e1e2e")
        fg = self._preview_color("foreground", "#cdd6f4")
        muted = self._preview_color("muted", "#7f849c")
        accent = self._preview_color("accent", "#38bdf8")
        header_bg = self._preview_color("header_bg", "#27273a")
        border = self._preview_color("border", "#45475a")
        sel_bg = self._preview_color("selection_background", accent)
        sel_fg = self._preview_color("selection_foreground", "#11111b")
        cursor = self._preview_color("cursor", accent)
        green = self._preview_color("green", "#22c55e")
        blue = self._preview_color("blue", "#3b82f6")
        magenta = self._preview_color("magenta", "#d946ef")
        cyan = self._preview_color("cyan", "#06b6d4")
        yellow = self._preview_color("yellow", "#eab308")
        mode_name = self.palette.mode if self.palette is not None else "dark"
        contrast_val = self.palette.fg_bg_contrast if self.palette is not None else 0.0

        s = max(0.85, min(width / 348.0, height / 186.0))
        pad_x = 14.0 * s

        # Full-bleed background
        self._set_hex_source(cr, bg)
        cr.rectangle(0.0, 0.0, width, height)  # type: ignore[attr-defined]
        cr.fill()  # type: ignore[attr-defined]

        # Titlebar
        hh = 24.0 * s
        self._set_hex_source(cr, header_bg)
        cr.rectangle(0.0, 0.0, width, hh)  # type: ignore[attr-defined]
        cr.fill()  # type: ignore[attr-defined]
        self._set_hex_source(cr, border)
        cr.rectangle(0.0, hh - 1.0, width, 1.0)  # type: ignore[attr-defined]
        cr.fill()  # type: ignore[attr-defined]
        for di, dcol in enumerate((
            self._preview_color("red", "#ef4444"),
            yellow,
            green,
        )):
            self._set_hex_source(cr, dcol, 0.88)
            cr.arc((13.0 + di * 11.0) * s, hh / 2.0, 3.1 * s, 0.0, 2.0 * math.pi)  # type: ignore[attr-defined]
            cr.fill()  # type: ignore[attr-defined]
        title_str = "ghostty — ~/pigmint"
        cr.select_font_face("monospace", 0, 0)  # type: ignore[attr-defined]
        cr.set_font_size(8.2 * s)  # type: ignore[attr-defined]
        text_ext = cr.text_extents(title_str)  # type: ignore[attr-defined]
        self._draw_cairo_text(cr, (width - text_ext.width) / 2.0, hh * 0.65, title_str, 8.2 * s, fg, mono=True)

        # Prompt line 1
        x = pad_x
        y = hh + 19.0 * s
        x += self._draw_cairo_text(cr, x, y, "yoni@mint ", 8.1 * s, green, bold=True, mono=True)
        x += self._draw_cairo_text(cr, x, y, "~/pigmint ", 8.1 * s, blue, mono=True)
        x += self._draw_cairo_text(cr, x, y, "main ", 8.1 * s, magenta, mono=True)
        self._draw_cairo_text(cr, x, y, "❯ pigmint status", 8.1 * s, fg, mono=True, max_width=width - x - pad_x)

        # Status lines 2-4
        col2 = pad_x + 54.0 * s
        self._draw_cairo_text(cr, pad_x, hh + 36.0 * s, "Theme   ", 8.0 * s, cyan, bold=True, mono=True)
        self._draw_cairo_text(cr, col2, hh + 36.0 * s, "Pigmint Studio", 8.0 * s, fg, mono=True)
        self._draw_cairo_text(cr, pad_x, hh + 51.0 * s, "Accent  ", 8.0 * s, accent, bold=True, mono=True)
        self._draw_cairo_text(cr, col2, hh + 51.0 * s, accent, 8.0 * s, accent, bold=True, mono=True)
        self._draw_cairo_text(cr, col2 + 64.0 * s, hh + 51.0 * s, f"Mode: {mode_name}", 8.0 * s, yellow, mono=True)
        self._draw_cairo_text(cr, pad_x, hh + 66.0 * s, "Status  ", 8.0 * s, cyan, bold=True, mono=True)
        self._draw_cairo_text(cr, col2, hh + 66.0 * s, "OK  •  9 targets ready", 8.0 * s, green, bold=True, mono=True)

        # Selection highlight bar (line 5)
        sel_w = min(width - 2.0 * pad_x, max(220.0 * s, width * 0.62))
        _rounded_rect_path(cr, pad_x - 2.0 * s, hh + 75.0 * s, sel_w, 15.5 * s, 3.0 * s)  # type: ignore[arg-type]
        self._set_hex_source(cr, sel_bg)
        cr.fill()  # type: ignore[attr-defined]
        sel_label = f"selected output  •  {contrast_val:.1f}:1" if contrast_val > 0 else "selected output"
        self._draw_cairo_text(cr, pad_x + 3.0 * s, hh + 85.8 * s, sel_label, 7.9 * s, sel_fg, bold=True, mono=True, max_width=sel_w - 8.0 * s)

        # 16 ANSI color blocks (color0..color7 and color8..color15) spanning gracefully
        gap = 5.5 * s
        grid_max_w = min(width - 2.0 * pad_x, 320.0 * s)
        block_w = max(22.0 * s, (grid_max_w - 7.0 * gap) / 8.0)
        block_h = 11.5 * s
        for row_i in range(2):
            by = hh + 99.0 * s + row_i * (block_h + 4.5 * s)
            for col_i in range(8):
                idx = row_i * 8 + col_i
                c_hex = self._preview_color(f"color{idx}", fg)
                bx = pad_x + col_i * (block_w + gap)
                _rounded_rect_path(cr, bx, by, block_w, block_h, 2.5 * s)  # type: ignore[arg-type]
                self._set_hex_source(cr, c_hex)
                cr.fill()  # type: ignore[attr-defined]
                _rounded_rect_path(cr, bx + 0.4, by + 0.4, block_w - 0.8, block_h - 0.8, 2.2 * s)  # type: ignore[arg-type]
                self._set_hex_source(cr, border, 0.55)
                cr.set_line_width(max(0.7, 0.65 * s))  # type: ignore[attr-defined]
                cr.stroke()  # type: ignore[attr-defined]

        # Bottom prompt with solid cursor block anchored cleanly to bottom edge
        prompt_y = height - 15.0 * s
        self._draw_cairo_text(cr, pad_x, prompt_y, "❯ ", 8.5 * s, green, bold=True, mono=True)
        self._set_hex_source(cr, cursor)
        cr.rectangle(pad_x + 14.0 * s, prompt_y - 9.5 * s, 6.5 * s, 12.0 * s)  # type: ignore[attr-defined]
        cr.fill()  # type: ignore[attr-defined]
        self._draw_cairo_text(cr, pad_x + 25.0 * s, prompt_y, "pigmint apply", 8.0 * s, muted, mono=True, alpha=0.58)

    def _draw_preview_browser(self, cr: object, width: float, height: float) -> None:
        fg = self._preview_color("foreground", "#cdd6f4")
        dark_fg = self._preview_color("dark_foreground", "#a6adc8")
        muted = self._preview_color("muted", "#7f849c")
        accent = self._preview_color("accent", "#38bdf8")
        secondary = self._preview_color("secondary", "#a855f7")
        on_accent = self._preview_color("on_accent", "#ffffff")
        header_bg = self._preview_color("header_bg", "#27273a")
        panel_bg = self._preview_color("panel_bg", "#181825")
        window_bg = self._preview_color("window_bg", "#1e1e2e")
        view_bg = self._preview_color("view_bg", "#181825")
        card_bg = self._preview_color("card_bg", "#252538")
        border = self._preview_color("border", "#45475a")
        green = self._preview_color("green", "#22c55e")
        blue = self._preview_color("blue", "#3b82f6")
        folder_body = self._preview_color("folder_body", accent)
        mode_str = (self.palette.mode.upper() if self.palette is not None else "DARK")
        extract_str = (self.palette.extract_mode if self.palette is not None else "auto")

        s = max(0.85, min(width / 348.0, height / 186.0))

        # Full-bleed viewport
        self._set_hex_source(cr, window_bg)
        cr.rectangle(0.0, 0.0, width, height)  # type: ignore[attr-defined]
        cr.fill()  # type: ignore[attr-defined]

        # Top tab strip (match calibrated Chromium/Firefox header surface without mixing complementary accent)
        self._set_hex_source(cr, header_bg)
        cr.rectangle(0.0, 0.0, width, 26.0 * s)  # type: ignore[attr-defined]
        cr.fill()  # type: ignore[attr-defined]
        # Active tab
        _rounded_rect_path(cr, 8.0 * s, 5.0 * s, 128.0 * s, 22.0 * s, 5.0 * s)  # type: ignore[arg-type]
        self._set_hex_source(cr, panel_bg)
        cr.fill()  # type: ignore[attr-defined]
        self._set_hex_source(cr, accent)
        cr.arc(19.0 * s, 15.5 * s, 3.0 * s, 0.0, 2.0 * math.pi)  # type: ignore[attr-defined]
        cr.fill()  # type: ignore[attr-defined]
        self._draw_cairo_text(cr, 26.0 * s, 18.2 * s, "Pigmint — Mint", 7.8 * s, fg, bold=True)
        # Inactive tab
        _rounded_rect_path(cr, 140.0 * s, 7.0 * s, 68.0 * s, 16.0 * s, 4.0 * s)  # type: ignore[arg-type]
        self._set_hex_source(cr, card_bg, 0.65)
        cr.fill()  # type: ignore[attr-defined]
        self._draw_cairo_text(cr, 152.0 * s, 18.0 * s, "GitHub", 7.6 * s, dark_fg)
        self._draw_cairo_text(cr, 216.0 * s, 18.5 * s, "+", 9.5 * s, muted, bold=True)
        # Window controls
        self._set_hex_source(cr, muted, 0.5)
        cr.arc(width - 37.0 * s, 13.0 * s, 3.3 * s, 0.0, 2.0 * math.pi)  # type: ignore[attr-defined]
        cr.fill()  # type: ignore[attr-defined]
        cr.arc(width - 25.0 * s, 13.0 * s, 3.3 * s, 0.0, 2.0 * math.pi)  # type: ignore[attr-defined]
        cr.fill()  # type: ignore[attr-defined]
        self._set_hex_source(cr, accent)
        cr.arc(width - 13.0 * s, 13.0 * s, 3.8 * s, 0.0, 2.0 * math.pi)  # type: ignore[attr-defined]
        cr.fill()  # type: ignore[attr-defined]

        # Navigation + omnibox bar
        self._set_hex_source(cr, panel_bg)
        cr.rectangle(0.0, 26.0 * s, width, 26.0 * s)  # type: ignore[attr-defined]
        cr.fill()  # type: ignore[attr-defined]
        self._draw_cairo_text(cr, 10.0 * s, 42.5 * s, "‹   ›   ↻", 9.6 * s, muted, bold=True)
        # Rounded URL omnibox with accent focus ring
        ox, oy, ow, oh = 60.0 * s, 30.0 * s, max(80.0, width - 74.0 * s), 18.0 * s
        _rounded_rect_path(cr, ox, oy, ow, oh, 9.0 * s)  # type: ignore[arg-type]
        self._set_hex_source(cr, view_bg)
        cr.fill()  # type: ignore[attr-defined]
        ring_w = max(1.2, 1.3 * s)
        _rounded_rect_path(cr, ox + ring_w * 0.5, oy + ring_w * 0.5, ow - ring_w, oh - ring_w, 9.0 * s - ring_w * 0.5)  # type: ignore[arg-type]
        self._set_hex_source(cr, accent)
        cr.set_line_width(ring_w)  # type: ignore[attr-defined]
        cr.stroke()  # type: ignore[attr-defined]
        self._set_hex_source(cr, green)
        cr.arc(ox + 10.5 * s, oy + oh / 2.0, 2.4 * s, 0.0, 2.0 * math.pi)  # type: ignore[attr-defined]
        cr.fill()  # type: ignore[attr-defined]
        self._draw_cairo_text(
            cr,
            ox + 18.0 * s,
            oy + 11.9 * s,
            "https://github.com/yonisirote/pigmint",
            7.4 * s,
            fg,
            max_width=ow - 26.0 * s,
        )

        # Bookmarks strip
        self._set_hex_source(cr, panel_bg)
        cr.rectangle(0.0, 52.0 * s, width, 18.0 * s)  # type: ignore[attr-defined]
        cr.fill()  # type: ignore[attr-defined]
        self._set_hex_source(cr, border)
        cr.rectangle(0.0, 70.0 * s - 1.0, width, 1.0)  # type: ignore[attr-defined]
        cr.fill()  # type: ignore[attr-defined]
        bms = (("Docs", accent), ("Themes", secondary), ("GitHub", blue), ("Mint", green))
        bx = 10.0 * s
        for label, dot_col in bms:
            bw = 54.0 * s
            _rounded_rect_path(cr, bx, 54.5 * s, bw, 12.0 * s, 3.5 * s)  # type: ignore[arg-type]
            self._set_hex_source(cr, card_bg)
            cr.fill()  # type: ignore[attr-defined]
            _rounded_rect_path(cr, bx + 0.4, 54.5 * s + 0.4, bw - 0.8, 12.0 * s - 0.8, 3.2 * s)  # type: ignore[arg-type]
            self._set_hex_source(cr, border, 0.65)
            cr.set_line_width(max(0.6, 0.55 * s))  # type: ignore[attr-defined]
            cr.stroke()  # type: ignore[attr-defined]
            self._set_hex_source(cr, dot_col)
            cr.arc(bx + 7.5 * s, 60.5 * s, 2.0 * s, 0.0, 2.0 * math.pi)  # type: ignore[attr-defined]
            cr.fill()  # type: ignore[attr-defined]
            self._draw_cairo_text(cr, bx + 13.0 * s, 63.0 * s, label, 6.7 * s, dark_fg)
            bx += bw + 6.0 * s

        # Dashboard card filling the entire viewport height cleanly
        cx, cy = 14.0 * s, 80.0 * s
        cw = max(120.0, width - 28.0 * s)
        ch = max(92.0 * s, height - cy - 12.0 * s)
        _rounded_rect_path(cr, cx, cy, cw, ch, 8.0 * s)  # type: ignore[arg-type]
        self._set_hex_source(cr, card_bg)
        cr.fill()  # type: ignore[attr-defined]
        _rounded_rect_path(cr, cx + 0.5, cy + 0.5, cw - 1.0, ch - 1.0, 7.5 * s)  # type: ignore[arg-type]
        self._set_hex_source(cr, border)
        cr.set_line_width(max(1.0, 0.9 * s))  # type: ignore[attr-defined]
        cr.stroke()  # type: ignore[attr-defined]

        self._draw_cairo_text(cr, cx + 14.0 * s, cy + 20.0 * s, "Pigmint Theme Studio", 10.6 * s, fg, bold=True)
        self._draw_cairo_text(
            cr,
            cx + 14.0 * s,
            cy + 33.0 * s,
            "Live wallpaper-derived palette for Linux Mint",
            7.6 * s,
            muted,
            max_width=cw - 28.0 * s,
        )

        # Primary CTA button & secondary badge
        _rounded_rect_path(cr, cx + 14.0 * s, cy + 42.0 * s, 80.0 * s, 17.5 * s, 5.0 * s)  # type: ignore[arg-type]
        self._set_hex_source(cr, accent)
        cr.fill()  # type: ignore[attr-defined]
        self._draw_cairo_text(cr, cx + 26.5 * s, cy + 53.5 * s, "Apply Theme", 7.6 * s, on_accent, bold=True)

        _rounded_rect_path(cr, cx + 101.0 * s, cy + 42.0 * s, 90.0 * s, 17.5 * s, 5.0 * s)  # type: ignore[arg-type]
        self._set_hex_source(cr, secondary, 0.22)
        cr.fill()  # type: ignore[attr-defined]
        _rounded_rect_path(cr, cx + 101.0 * s + 0.5, cy + 42.0 * s + 0.5, 90.0 * s - 1.0, 17.5 * s - 1.0, 4.6 * s)  # type: ignore[arg-type]
        self._set_hex_source(cr, secondary, 0.8)
        cr.set_line_width(max(0.8, 0.7 * s))  # type: ignore[attr-defined]
        cr.stroke()  # type: ignore[attr-defined]
        self._draw_cairo_text(
            cr,
            cx + 109.0 * s,
            cy + 53.3 * s,
            f"{mode_str} • {extract_str}",
            7.0 * s,
            fg,
            bold=True,
            max_width=76.0 * s,
        )

        # 3 accent-tinted mini tiles anchored neatly to fill lower card area
        tiles = (
            ("Accent", accent, _mix_hex(card_bg, accent, 0.22)),
            ("Secondary", secondary, _mix_hex(card_bg, secondary, 0.22)),
            ("Folders", folder_body, panel_bg),
        )
        tile_w = (cw - 28.0 * s - 16.0 * s) / 3.0
        tile_h = max(24.0 * s, min(38.0 * s, ch - 76.0 * s))
        ty = cy + ch - tile_h - 10.0 * s
        for ti, (tlabel, tcol, tbg) in enumerate(tiles):
            tx = cx + 14.0 * s + ti * (tile_w + 8.0 * s)
            _rounded_rect_path(cr, tx, ty, tile_w, tile_h, 5.0 * s)  # type: ignore[arg-type]
            self._set_hex_source(cr, tbg)
            cr.fill()  # type: ignore[attr-defined]
            _rounded_rect_path(cr, tx + 0.4, ty + 0.4, tile_w - 0.8, tile_h - 0.8, 4.6 * s)  # type: ignore[arg-type]
            self._set_hex_source(cr, _mix_hex(border, tcol, 0.35), 0.85)
            cr.set_line_width(max(0.8, 0.7 * s))  # type: ignore[attr-defined]
            cr.stroke()  # type: ignore[attr-defined]
            self._set_hex_source(cr, tcol)
            cr.arc(tx + 10.5 * s, ty + tile_h / 2.0, 3.8 * s, 0.0, 2.0 * math.pi)  # type: ignore[attr-defined]
            cr.fill()  # type: ignore[attr-defined]
            self._draw_cairo_text(cr, tx + 19.0 * s, ty + tile_h / 2.0 - 1.8 * s, tlabel, 6.8 * s, muted)
            self._draw_cairo_text(cr, tx + 19.0 * s, ty + tile_h / 2.0 + 7.2 * s, tcol, 7.0 * s, fg, mono=True)

    def _on_draw_preview(self, widget: "Gtk.DrawingArea", cr: object) -> bool:
        width = widget.get_allocated_width()
        height = widget.get_allocated_height()
        if width <= 1:
            width = 620
        if height <= 1:
            height = 340

        cr.save()  # type: ignore[attr-defined]
        _rounded_rect_path(cr, 0.0, 0.0, float(width), float(height), 10.0)  # type: ignore[arg-type]
        cr.clip()  # type: ignore[attr-defined]
        mode = self._preview_mode
        if mode == "wallpaper":
            self._draw_wallpaper_cover(cr, float(width), float(height))
            if self._preview_pixbuf is None:
                text = "No wallpaper selected"
                cr.select_font_face("sans-serif", 0, 0)  # type: ignore[attr-defined]
                cr.set_font_size(14.0)  # type: ignore[attr-defined]
                ext = cr.text_extents(text)  # type: ignore[attr-defined]
                self._draw_cairo_text(
                    cr,
                    (width - ext.width) / 2.0 - ext.x_bearing,
                    (height - ext.height) / 2.0 - ext.y_bearing,
                    text,
                    14.0,
                    self._preview_color("muted", "#9ca3af"),
                )
        elif mode == "files":
            self._draw_preview_files(cr, float(width), float(height))
        elif mode == "terminal":
            self._draw_preview_terminal(cr, float(width), float(height))
        elif mode == "browser":
            self._draw_preview_browser(cr, float(width), float(height))
        else:
            self._draw_preview_all(cr, float(width), float(height))
        cr.restore()  # type: ignore[attr-defined]

        border_color = self._preview_color("border", "#6b7280")
        r, g, b = _hex_to_rgb_float(border_color)
        cr.save()  # type: ignore[attr-defined]
        _rounded_rect_path(  # type: ignore[arg-type]
            cr, 0.5, 0.5, max(0.0, width - 1.0), max(0.0, height - 1.0), 9.5
        )
        cr.set_source_rgb(r, g, b)  # type: ignore[attr-defined]
        cr.set_line_width(1.0)  # type: ignore[attr-defined]
        cr.stroke()  # type: ignore[attr-defined]
        cr.restore()  # type: ignore[attr-defined]
        return False

    def _draw_gallery_thumb(self, widget: "Gtk.DrawingArea", cr: object) -> bool:
        width = widget.get_allocated_width()
        height = widget.get_allocated_height()
        if width <= 1:
            width = 102
        if height <= 1:
            height = 62

        pb = getattr(widget, "_pigmint_pixbuf", None)
        cr.save()  # type: ignore[attr-defined]
        _rounded_rect_path(cr, 0.0, 0.0, float(width), float(height), 6.0)  # type: ignore[attr-defined]
        cr.clip()  # type: ignore[attr-defined]
        if pb is not None:
            pw = pb.get_width()
            ph = pb.get_height()
            if pw > 0 and ph > 0:
                scale = max(width / float(pw), height / float(ph))
                dx = (width - pw * scale) / 2.0
                dy = (height - ph * scale) / 2.0
                cr.translate(dx, dy)  # type: ignore[attr-defined]
                cr.scale(scale, scale)  # type: ignore[attr-defined]
                Gdk.cairo_set_source_pixbuf(cr, pb, 0, 0)
                cr.paint()  # type: ignore[attr-defined]
        else:
            cr.set_source_rgba(0.35, 0.38, 0.43, 0.35)  # type: ignore[attr-defined]
            cr.rectangle(0, 0, width, height)  # type: ignore[attr-defined]
            cr.fill()  # type: ignore[attr-defined]
        cr.restore()  # type: ignore[attr-defined]

        cr.save()  # type: ignore[attr-defined]
        _rounded_rect_path(  # type: ignore[arg-type]
            cr, 0.5, 0.5, max(0.0, width - 1.0), max(0.0, height - 1.0), 5.5
        )
        cr.set_source_rgba(0.0, 0.0, 0.0, 0.22)  # type: ignore[attr-defined]
        cr.set_line_width(1.0)  # type: ignore[attr-defined]
        cr.stroke()  # type: ignore[attr-defined]
        cr.restore()  # type: ignore[attr-defined]
        return False

    def _cancel_recompute_timer(self) -> None:
        if self._recompute_timer_id is not None:
            try:
                GLib.source_remove(self._recompute_timer_id)
            except Exception:
                pass
            self._recompute_timer_id = None

    def _schedule_recompute(self, delay_ms: int = 35) -> None:
        if self._destroyed:
            return
        self._cancel_recompute_timer()
        if GLib is None:
            self._recompute_palette()
            return
        try:
            self._recompute_timer_id = GLib.timeout_add(
                delay_ms, self._on_recompute_timeout
            )
        except Exception:
            self._recompute_timer_id = None
            self._recompute_palette()

    def _on_recompute_timeout(self) -> bool:
        self._recompute_timer_id = None
        self._recompute_palette()
        return False

    def _recompute_palette(self) -> None:
        self._cancel_recompute_timer()
        if self._destroyed:
            return
        if self.current_wallpaper is None or not self.current_wallpaper.is_file():
            return
        try:
            wallpaper = self.current_wallpaper
            kwargs: Dict[str, Any] = {
                "mode": self._selected_mode(),
                "extract_mode": self.extract_combo.get_active_text() or "auto",
                "surface_tint": float(self.tint_scale.get_value()),
                "saturation": float(self.sat_scale.get_value()),
                "accent_override": self._selected_accent_override(),
            }
            hue_shift = float(self.hue_scale.get_value())
            if _supports_kwarg(self.engine.extract, "hue_shift"):
                kwargs["hue_shift"] = hue_shift
        except Exception as exc:
            self._set_status(f"Error: {exc}")
            return

        self._extract_gen += 1
        request = {
            "gen": self._extract_gen,
            "wallpaper": wallpaper,
            "kwargs": kwargs,
        }
        with self._extract_lock:
            # Keep at most one active extraction and one latest-request-wins pending
            # request. Continuous slider drags therefore cannot create a thread storm.
            self._extract_pending = request
            if self._extract_worker_running:
                return
            self._extract_worker_running = True

        threading.Thread(target=self._extract_worker, daemon=True).start()

    def _extract_worker(self) -> None:
        while True:
            with self._extract_lock:
                request = self._extract_pending
                self._extract_pending = None
                if request is None:
                    self._extract_worker_running = False
                    return
            gen = int(request["gen"])
            try:
                pal = self.engine.extract(
                    request["wallpaper"], **request["kwargs"]
                )
            except Exception as exc:
                try:
                    GLib.idle_add(self._on_palette_error, gen, str(exc))
                except Exception:
                    pass
                continue
            try:
                GLib.idle_add(self._on_palette_ready, gen, pal)
            except Exception:
                pass

    def _on_palette_ready(self, gen: int, pal: Palette) -> bool:
        if self._destroyed or gen != self._extract_gen:
            return False
        self.palette = pal
        try:
            self._render_swatches(pal)
        except Exception as exc:
            self._set_status(f"Error: {exc}")
        return False

    def _on_palette_error(self, gen: int, message: str) -> bool:
        if self._destroyed or gen != self._extract_gen:
            return False
        self._set_status(f"Error: {message}")
        return False

    def _clear_palette_preview(self) -> None:
        self.palette = None
        for state, (label, _attr) in zip(self._swatch_states, _SWATCH_SPECS):
            state["hex"] = "#808080"
            if state["hex_lbl"] is not None:
                state["hex_lbl"].set_text("—")
            btn = state.get("btn")
            if btn is not None:
                btn.set_sensitive(False)
                btn.set_tooltip_text(f"{label} — select or apply a wallpaper to generate a palette")
            state["area"].queue_draw()
        self.mode_badge.set_text("—")
        self.body_badge.set_text("Body —")
        self.accent_badge.set_text("Accent —")
        self.preview_area.queue_draw()

    def _render_swatches(self, pal: Palette) -> None:
        for state, (label, attr) in zip(self._swatch_states, _SWATCH_SPECS):
            color_hex = str(getattr(pal, attr, "#000000"))
            state["hex"] = color_hex
            if state["name_lbl"] is not None:
                state["name_lbl"].set_text(label)
            if state["hex_lbl"] is not None:
                state["hex_lbl"].set_text(color_hex)
            btn = state.get("btn")
            if btn is not None:
                btn.set_sensitive(not self._busy)
                btn.set_tooltip_text(
                    f"{label} ({color_hex}) — Left-click: copy • Right-click: set accent"
                )
                _set_accessible_label(
                    btn,
                    f"{label} color {color_hex}",
                    "Activate to copy. Right-click to use as the custom accent.",
                )
            state["area"].queue_draw()

        if not self.override_check.get_active() and isinstance(pal.accent, str):
            self._set_accent_button_hex(pal.accent)

        body_grade = _contrast_grade(pal.fg_bg_contrast)
        accent_grade = _contrast_grade(pal.on_accent_contrast)
        self.mode_badge.set_text(pal.mode.upper())
        self.body_badge.set_text(f"Body {pal.fg_bg_contrast:.1f}:1 {body_grade}")
        self.accent_badge.set_text(f"Accent {pal.on_accent_contrast:.1f}:1 {accent_grade}")

        # Live-theme the Pigmint studio window itself (scoped classes only).
        # Reuse one CSS provider and update it in place.
        try:
            if self._css_provider is None:
                provider = _create_swatch_css_provider(pal)
                self._css_provider = provider
                screen = self.window.get_screen()
                if screen is not None:
                    Gtk.StyleContext.add_provider_for_screen(
                        screen, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
                    )
            else:
                self._css_provider.load_from_data(_build_swatch_css(pal).encode("utf-8"))
        except Exception:
            pass
        try:
            self.preview_area.queue_draw()
        except Exception:
            pass

    def _draw_swatch(self, widget: "Gtk.DrawingArea", cr: object, index: int) -> bool:
        hex_color = "#000000"
        if 0 <= index < len(self._swatch_states):
            hex_color = str(self._swatch_states[index].get("hex", "#000000"))
        width = widget.get_allocated_width()
        height = widget.get_allocated_height()
        if width <= 1:
            width = 54
        if height <= 1:
            height = 20
        r, g, b = _hex_to_rgb_float(hex_color)
        cr.save()  # type: ignore[attr-defined]
        _rounded_rect_path(cr, 0.0, 0.0, float(width), float(height), 5.0)  # type: ignore[arg-type]
        cr.set_source_rgb(r, g, b)  # type: ignore[attr-defined]
        cr.fill()  # type: ignore[attr-defined]
        _rounded_rect_path(  # type: ignore[arg-type]
            cr, 0.5, 0.5, max(0.0, width - 1.0), max(0.0, height - 1.0), 4.5
        )
        cr.set_source_rgba(0.5, 0.5, 0.5, 0.35)  # type: ignore[attr-defined]
        cr.set_line_width(1.0)  # type: ignore[attr-defined]
        cr.stroke()  # type: ignore[attr-defined]
        cr.restore()  # type: ignore[attr-defined]
        return False

    def _on_swatch_clicked(self, _btn: "Gtk.Button", index: int) -> None:
        try:
            if not (0 <= index < len(self._swatch_states)):
                return
            color_hex = str(self._swatch_states[index].get("hex", "#000000"))
            clipboard = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
            clipboard.set_text(color_hex, -1)
            try:
                clipboard.store()
            except Exception:
                pass
            self._set_status(f"Copied {color_hex}")
        except Exception as exc:
            self._set_status(f"Copy failed: {exc}")

    def _on_swatch_button_press(
        self, _btn: "Gtk.Button", event: object, index: int
    ) -> bool:
        try:
            if (
                getattr(event, "type", None) != Gdk.EventType.BUTTON_PRESS
                or getattr(event, "button", 0) != 3
            ):
                return False
            if self._busy or not (0 <= index < len(self._swatch_states)):
                return True
            color_hex = str(self._swatch_states[index].get("hex", "#000000"))
            was_active = self.override_check.get_active()
            self._set_accent_button_hex(color_hex)
            if not was_active:
                self.override_check.set_active(True)
            else:
                self._schedule_recompute()
            self._set_status(f"Accent override set to {color_hex}")
            return True
        except Exception as exc:
            self._set_status(f"Accent override failed: {exc}")
            return True

    def _build_tuning_help_popover(self) -> "Gtk.Popover":
        popover = Gtk.Popover.new(self.tuning_help_btn)
        popover.set_position(Gtk.PositionType.BOTTOM)
        popover.set_modal(True)
        popover.get_style_context().add_class("pigmint-popover")

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_border_width(12)

        title = Gtk.Label(label="Palette Tuning Guide")
        title.set_xalign(0.0)
        title.get_style_context().add_class("pigmint-popover-title")
        box.pack_start(title, False, False, 0)

        for dial_name, description in _TUNING_HELP_ENTRIES:
            row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
            name_lbl = Gtk.Label(label=dial_name)
            name_lbl.set_xalign(0.0)
            name_lbl.get_style_context().add_class("pigmint-popover-dial")
            row.pack_start(name_lbl, False, False, 0)

            desc_lbl = Gtk.Label(label=description)
            desc_lbl.set_xalign(0.0)
            desc_lbl.set_line_wrap(True)
            desc_lbl.set_max_width_chars(44)
            desc_lbl.get_style_context().add_class("pigmint-popover-item")
            row.pack_start(desc_lbl, False, False, 0)
            box.pack_start(row, False, False, 0)

        sep = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL)
        box.pack_start(sep, False, False, 0)

        tip = Gtk.Label(
            label="Tip: Right-click any swatch to set a custom accent, or click Reset to restore defaults."
        )
        tip.set_xalign(0.0)
        tip.set_line_wrap(True)
        tip.set_max_width_chars(44)
        tip.get_style_context().add_class("pigmint-popover-tip")
        box.pack_start(tip, False, False, 0)

        box.show_all()
        popover.add(box)
        return popover

    def _on_tuning_help_clicked(self, _btn: "Gtk.Button") -> None:
        try:
            if self._tuning_help_popover is None:
                self._tuning_help_popover = self._build_tuning_help_popover()
            if self._tuning_help_popover.get_visible():
                self._tuning_help_popover.popdown()
            else:
                self._tuning_help_popover.popup()
        except Exception:
            pass

    def _on_reset_tuning_clicked(self, _btn: "Gtk.Button") -> None:
        if self._busy:
            return
        self._param_guard = True
        try:
            self.rb_auto.set_active(True)
            for idx, em in enumerate(EXTRACT_MODES):
                if em == "auto":
                    self.extract_combo.set_active(idx)
                    break
            else:
                self.extract_combo.set_active(0)
            self.tint_scale.set_value(0.45)
            self.tint_readout.set_text("45%")
            self.sat_scale.set_value(1.0)
            self.sat_readout.set_text("1.00×")
            self.hue_scale.set_value(0.0)
            self.hue_readout.set_text(_format_hue_shift(0.0))
            self.override_check.set_active(False)
            self.accent_btn.set_sensitive(False)
        finally:
            self._param_guard = False
        self._recompute_palette()
        self._set_status("Palette tuning reset to defaults")

    def _on_tint_changed(self, scale: "Gtk.Scale") -> None:
        try:
            value = float(scale.get_value())
            self.tint_readout.set_text(f"{int(round(value * 100))}%")
        except Exception:
            pass
        if self._param_guard:
            return
        self._schedule_recompute()

    def _on_sat_changed(self, scale: "Gtk.Scale") -> None:
        try:
            value = float(scale.get_value())
            self.sat_readout.set_text(f"{value:.2f}×")
        except Exception:
            pass
        if self._param_guard:
            return
        self._schedule_recompute()

    def _on_hue_changed(self, scale: "Gtk.Scale") -> None:
        try:
            value = float(scale.get_value())
            self.hue_readout.set_text(_format_hue_shift(value))
        except Exception:
            pass
        if self._param_guard:
            return
        self._schedule_recompute()

    def _on_shuffle_wallpaper(self, _btn: "Gtk.Button") -> None:
        if self._busy:
            return
        candidates: List[Path] = []
        seen: set[Path] = set()
        sources = list(_discover_wallpapers(self.paths.home, self.config))
        sources.extend(wp for wp, _tile in self._gallery_tiles)
        for wp in sources:
            if not wp.is_file():
                continue
            try:
                resolved = wp.resolve()
            except Exception:
                resolved = wp
            if resolved in seen:
                continue
            seen.add(resolved)
            if not _paths_equal(wp, self.current_wallpaper):
                candidates.append(wp)
        if not candidates:
            self._set_status("No other wallpapers found")
            return
        chosen = random.choice(candidates)
        if self._add_gallery_tile(chosen):
            threading.Thread(
                target=self._load_gallery_thumbnails,
                args=([chosen],),
                daemon=True,
            ).start()
        self._select_wallpaper(chosen)
        self._set_status(f"Shuffled to {chosen.name}")

    def _selected_saved_theme(self) -> Optional[str]:
        try:
            if self.theme_combo.get_active() <= 0:
                return None
            text = (self.theme_combo.get_active_text() or "").strip()
            if not text or text == _THEME_PLACEHOLDER:
                return None
            return text
        except Exception:
            return None

    def _refresh_saved_themes(self, select_name: Optional[str] = None) -> None:
        list_fn = getattr(self.engine, "list_saved_themes", None)
        names: List[str] = []
        if callable(list_fn):
            try:
                raw = list_fn()
                names = [str(n) for n in raw if str(n).strip()]
            except Exception:
                names = []
        self._theme_combo_guard = True
        try:
            self.theme_combo.remove_all()
            self.theme_combo.append_text(_THEME_PLACEHOLDER)
            active_idx = 0
            for idx, name in enumerate(names, start=1):
                self.theme_combo.append_text(name)
                if select_name is not None and name == select_name:
                    active_idx = idx
            self.theme_combo.set_active(active_idx)
        finally:
            self._theme_combo_guard = False
        try:
            self.delete_theme_btn.set_sensitive(
                not self._busy and self._selected_saved_theme() is not None
            )
        except Exception:
            pass

    def _on_theme_combo_changed(self, _combo: "Gtk.ComboBoxText") -> None:
        if self._theme_combo_guard or self._busy:
            return
        name = self._selected_saved_theme()
        self.delete_theme_btn.set_sensitive(name is not None and not self._busy)
        if name is None:
            return
        load_fn = getattr(self.engine, "load_theme", None)
        if not callable(load_fn):
            self._set_status("Saved themes not supported")
            return
        self._set_busy(True)
        self._set_status(f"Loading theme '{name}'…")

        def _worker() -> None:
            try:
                report = load_fn(name)
            except Exception as exc:
                GLib.idle_add(self._on_load_theme_error, name, str(exc))
                return
            GLib.idle_add(self._on_load_theme_done, name, report)

        threading.Thread(target=_worker, daemon=True).start()

    def _sync_controls_from_state(self, report: object) -> None:
        try:
            self.config = PigmintConfig.load(self.paths.config_file)
        except Exception:
            pass
        state = load_state(self.paths)
        pal = getattr(report, "palette", None)
        self._param_guard = True
        try:
            mode = getattr(pal, "mode", None) or getattr(self.config, "mode", "auto")
            if mode == "dark":
                self.rb_dark.set_active(True)
            elif mode == "light":
                self.rb_light.set_active(True)
            else:
                self.rb_auto.set_active(True)

            extract_mode = (
                getattr(pal, "extract_mode", None)
                or getattr(self.config, "extract_mode", "auto")
            )
            for idx, em in enumerate(EXTRACT_MODES):
                if em == extract_mode:
                    self.extract_combo.set_active(idx)
                    break

            tint = float(
                getattr(pal, "surface_tint", getattr(self.config, "surface_tint", 0.45))
            )
            self.tint_scale.set_value(tint)
            self.tint_readout.set_text(f"{int(round(tint * 100))}%")

            sat = float(getattr(pal, "saturation", getattr(self.config, "saturation", 1.0)))
            self.sat_scale.set_value(sat)
            self.sat_readout.set_text(f"{sat:.2f}×")

            hue = _clamp_hue_shift(
                getattr(pal, "hue_shift", getattr(self.config, "hue_shift", 0.0))
            )
            self.hue_scale.set_value(hue)
            self.hue_readout.set_text(_format_hue_shift(hue))

            raw_override = state.get("accent_override")
            if isinstance(raw_override, str) and raw_override.strip():
                if self._set_accent_button_hex(raw_override.strip()):
                    self.override_check.set_active(True)
            else:
                self.override_check.set_active(False)

            targets = getattr(self.config, "targets", {}) or {}
            for key, cb in self.target_checks.items():
                if key in targets:
                    cb.set_active(bool(targets[key]))
            self._select_icon_base(
                state.get("icon_base") or getattr(self.config, "icon_base", "auto")
            )
            self._update_icon_base_sensitivity()
        finally:
            self._param_guard = False

        wp_raw = getattr(pal, "wallpaper", None) or state.get("wallpaper")
        wp_path: Optional[Path] = None
        if wp_raw:
            cand = Path(str(wp_raw))
            if cand.is_file():
                wp_path = cand
        if wp_path is not None:
            if self._add_gallery_tile(wp_path):
                threading.Thread(
                    target=self._load_gallery_thumbnails,
                    args=([wp_path],),
                    daemon=True,
                ).start()
            self._load_wallpaper_preview(wp_path)

        if pal is not None:
            self.palette = pal
            self._render_swatches(pal)
        elif wp_path is not None:
            self._recompute_palette()

    def _on_load_theme_done(self, name: str, report: object) -> bool:
        if self._destroyed:
            return False
        try:
            self._set_busy(False)
            self._sync_controls_from_state(report)
            pal = getattr(report, "palette", None)
            accent = getattr(pal, "accent", "") if pal is not None else ""
            failed_names, failed_detail = self._failed_target_details(report)
            if bool(getattr(report, "ok", True)) and not failed_names:
                self._refresh_saved_themes(select_name=name)
                msg = f"Loaded theme '{name}'"
                if accent:
                    msg += f" ({accent})"
                self._set_status(msg)
            else:
                self._refresh_saved_themes()
                names = ", ".join(failed_names) if failed_names else "unknown target"
                detail = failed_detail or "One or more targets failed"
                self._set_status(f"Load failed: {names}", detail)
                self._show_error_dialog(f"Could not fully load '{name}'", detail)
            self._update_undo_sensitivity()
        except Exception as exc:
            try:
                self._set_busy(False)
                self._set_status(f"Loaded theme with UI error: {exc}")
            except Exception:
                pass
        return False

    def _on_load_theme_error(self, name: str, message: str) -> bool:
        if self._destroyed:
            return False
        try:
            self._set_busy(False)
            self._refresh_saved_themes()
            self._set_status(f"Load '{name}' failed: {message}", message)
            self._update_undo_sensitivity()
        except Exception:
            pass
        return False

    def _on_save_theme_clicked(self, _btn: "Gtk.Button") -> None:
        if self._busy:
            return
        save_fn = getattr(self.engine, "save_theme", None)
        if not callable(save_fn):
            self._set_status("Saved themes not supported")
            return
        dialog = Gtk.Dialog(
            title="Apply & Save Theme Blueprint",
            transient_for=self.window,
            modal=True,
        )
        dialog.add_buttons(
            Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL,
            Gtk.STOCK_SAVE, Gtk.ResponseType.OK,
        )
        dialog.set_default_response(Gtk.ResponseType.OK)
        box = dialog.get_content_area()
        box.set_spacing(8)
        box.set_border_width(12)
        prompt = Gtk.Label(label="Apply this theme system-wide and save it as:")
        prompt.set_xalign(0.0)
        box.pack_start(prompt, False, False, 0)
        entry = Gtk.Entry()
        entry.set_activates_default(True)
        entry.set_width_chars(28)
        if self.current_wallpaper is not None:
            entry.set_text(self.current_wallpaper.stem)
        box.pack_start(entry, False, False, 0)
        dialog.show_all()
        try:
            response = dialog.run()
            name = entry.get_text().strip() if response == Gtk.ResponseType.OK else ""
        finally:
            dialog.destroy()
        if response != Gtk.ResponseType.OK:
            return
        if not name:
            self._set_status("Theme name cannot be empty")
            return
        if self.current_wallpaper is None:
            self._set_status("Select a wallpaper first")
            return
        clean_name = "".join(c for c in name if c.isalnum() or c in "-_ ").strip()
        if clean_name != name:
            self._set_status(
                "Theme names may only contain letters, numbers, spaces, hyphens, and underscores"
            )
            return
        if name in self.engine.list_saved_themes():
            overwrite = Gtk.MessageDialog(
                transient_for=self.window,
                modal=True,
                message_type=Gtk.MessageType.QUESTION,
                buttons=Gtk.ButtonsType.OK_CANCEL,
                text=f"Overwrite saved theme '{name}'?",
            )
            overwrite.format_secondary_text(
                "The existing blueprint will be replaced after the theme applies successfully."
            )
            try:
                overwrite_response = overwrite.run()
            finally:
                overwrite.destroy()
            if overwrite_response != Gtk.ResponseType.OK:
                return

        hue_shift, selected_base, config_error = self._collect_and_save_config()
        wp = self.current_wallpaper
        acc_ov = self._selected_accent_override()
        mode = self.config.mode
        extract_mode = self.config.extract_mode
        surface_tint = self.config.surface_tint
        saturation = self.config.saturation

        self._set_busy(True)
        if config_error:
            self._set_status(
                f"Applying & saving '{name}'…",
                f"Config save failed: {config_error}",
            )
        else:
            self._set_status(f"Applying & saving '{name}'…")

        def _worker() -> None:
            started = time.perf_counter()
            report: Optional[object] = None
            save_error: Optional[str] = None
            apply_error: Optional[str] = None
            try:
                kwargs: Dict[str, Any] = {
                    "wallpaper": wp,
                    "mode": mode,
                    "extract_mode": extract_mode,
                    "surface_tint": surface_tint,
                    "saturation": saturation,
                    "accent_override": acc_ov,
                    "set_wallpaper": True,
                }
                if _supports_kwarg(self.engine.apply, "hue_shift"):
                    kwargs["hue_shift"] = hue_shift
                if _supports_kwarg(self.engine.apply, "icon_base"):
                    kwargs["icon_base"] = selected_base
                report = self.engine.apply(**kwargs)
                if getattr(report, "ok", False):
                    try:
                        save_fn(name)
                    except Exception as exc:
                        save_error = str(exc)
            except Exception as exc:
                apply_error = str(exc)
            elapsed_sec = time.perf_counter() - started
            GLib.idle_add(
                self._on_save_theme_done,
                name,
                report,
                elapsed_sec,
                save_error,
                apply_error,
                config_error,
            )

        threading.Thread(target=_worker, daemon=True).start()

    def _on_save_theme_done(
        self,
        name: str,
        report: Optional[object],
        elapsed_sec: float,
        save_error: Optional[str] = None,
        apply_error: Optional[str] = None,
        config_error: Optional[str] = None,
    ) -> bool:
        if self._destroyed:
            return False
        try:
            self._set_busy(False)
            if apply_error is not None:
                tooltip = apply_error
                if config_error:
                    tooltip += f"\nConfig save failed: {config_error}"
                self._set_status(f"Save '{name}' failed: {apply_error}", tooltip)
            else:
                failed_names, failed_detail = self._failed_target_details(report)
                report_ok = bool(getattr(report, "ok", True)) and not failed_names
                if not report_ok:
                    names = ", ".join(failed_names) if failed_names else "unknown target"
                    tooltip = failed_detail or "One or more targets failed"
                    if config_error:
                        tooltip += f"\nConfig save failed: {config_error}"
                    self._set_status(
                        f"Apply failed before saving '{name}': {names}",
                        tooltip,
                    )
                elif save_error is not None:
                    tooltip = save_error
                    if config_error:
                        tooltip += f"\nConfig save failed: {config_error}"
                    self._set_status(
                        f"Applied, but save '{name}' failed: {save_error}",
                        tooltip,
                    )
                else:
                    self._refresh_saved_themes(select_name=name)
                    message = f"Saved & applied '{name}' in {elapsed_sec:.1f}s"
                    tooltip = None
                    if config_error:
                        message += " · config not saved"
                        tooltip = f"Config save failed: {config_error}"
                    self._set_status(message, tooltip)
            self._update_undo_sensitivity()
        except Exception as exc:
            try:
                self._set_busy(False)
                self._set_status(f"Save finished with UI error: {exc}")
            except Exception:
                pass
        return False

    def _on_delete_theme_clicked(self, _btn: "Gtk.Button") -> None:
        if self._busy:
            return
        name = self._selected_saved_theme()
        if name is None:
            return
        delete_fn = getattr(self.engine, "delete_theme", None)
        if not callable(delete_fn):
            self._set_status("Saved themes not supported")
            return
        dialog = Gtk.MessageDialog(
            transient_for=self.window,
            modal=True,
            message_type=Gtk.MessageType.QUESTION,
            buttons=Gtk.ButtonsType.OK_CANCEL,
            text=f"Delete saved theme '{name}'?",
        )
        try:
            response = dialog.run()
        finally:
            dialog.destroy()
        if response != Gtk.ResponseType.OK:
            return
        try:
            deleted = delete_fn(name)
            self._refresh_saved_themes()
            if deleted:
                self._set_status(f"Deleted theme '{name}'")
            else:
                self._set_status(f"Theme '{name}' not found")
        except Exception as exc:
            self._set_status(f"Delete failed: {exc}", str(exc))

    def _on_import_omarchy_clicked(self, _btn: "Gtk.Button") -> None:
        if self._busy:
            return
        import_fn = getattr(self.engine, "import_omarchy", None)
        if not callable(import_fn):
            self._set_status("Omarchy import not supported")
            return
        dialog = Gtk.FileChooserDialog(
            title="Import Omarchy Theme (colors.toml)",
            parent=self.window,
            action=Gtk.FileChooserAction.OPEN,
        )
        dialog.add_buttons(
            Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL,
            Gtk.STOCK_OPEN, Gtk.ResponseType.OK,
        )
        toml_filter = Gtk.FileFilter()
        toml_filter.set_name("Omarchy theme (colors.toml, *.toml)")
        toml_filter.add_pattern("colors.toml")
        toml_filter.add_pattern("*.toml")
        toml_filter.add_pattern("*.TOML")
        dialog.add_filter(toml_filter)
        all_filter = Gtk.FileFilter()
        all_filter.set_name("All files")
        all_filter.add_pattern("*")
        dialog.add_filter(all_filter)
        try:
            response = dialog.run()
            filename = dialog.get_filename() if response == Gtk.ResponseType.OK else None
            chosen = Path(filename) if filename else None
        finally:
            dialog.destroy()
        if chosen is None:
            return

        self._set_busy(True)
        self._set_status(f"Importing Omarchy theme '{chosen.name}'…")

        def _worker() -> None:
            started = time.perf_counter()
            try:
                report = import_fn(chosen)
            except Exception as exc:
                GLib.idle_add(self._on_import_omarchy_error, str(exc))
                return
            elapsed_sec = time.perf_counter() - started
            GLib.idle_add(self._on_import_omarchy_done, report, elapsed_sec)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_import_omarchy_done(
        self, report: object, elapsed_sec: float = 0.0
    ) -> bool:
        if self._destroyed:
            return False
        try:
            self._set_busy(False)
            self._sync_controls_from_state(report)
            failed_names, failed_detail = self._failed_target_details(report)
            if bool(getattr(report, "ok", True)) and not failed_names:
                self._set_status(f"Imported Omarchy theme in {elapsed_sec:.1f}s")
            else:
                names = ", ".join(failed_names) if failed_names else "unknown target"
                detail = failed_detail or "One or more targets failed"
                self._set_status(f"Import failed: {names}", detail)
                self._show_error_dialog("Could not fully import the Omarchy theme", detail)
            self._update_undo_sensitivity()
        except Exception as exc:
            try:
                self._set_busy(False)
                self._set_status(f"Imported theme with UI error: {exc}")
            except Exception:
                pass
        return False

    def _on_import_omarchy_error(self, message: str) -> bool:
        if self._destroyed:
            return False
        try:
            self._set_busy(False)
            self._set_status(f"Import failed: {message}", message)
            self._update_undo_sensitivity()
        except Exception:
            pass
        return False

    def _on_add_wallpapers_clicked(self, _btn: "Gtk.Button") -> None:
        if self._busy:
            return
        dialog = Gtk.FileChooserDialog(
            title="Add Wallpaper Images",
            parent=self.window,
            action=Gtk.FileChooserAction.OPEN,
        )
        dialog.set_select_multiple(True)
        dialog.add_buttons(
            Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL,
            Gtk.STOCK_OPEN, Gtk.ResponseType.OK,
        )
        img_filter = Gtk.FileFilter()
        img_filter.set_name("Images (PNG, JPG, WebP)")
        for pat in (
            "*.png",
            "*.jpg",
            "*.jpeg",
            "*.webp",
            "*.PNG",
            "*.JPG",
            "*.JPEG",
            "*.WEBP",
        ):
            img_filter.add_pattern(pat)
        dialog.add_filter(img_filter)
        all_filter = Gtk.FileFilter()
        all_filter.set_name("All files")
        all_filter.add_pattern("*")
        dialog.add_filter(all_filter)
        try:
            response = dialog.run()
            filenames = (
                dialog.get_filenames() if response == Gtk.ResponseType.OK else []
            )
        finally:
            dialog.destroy()
        chosen = [
            Path(f)
            for f in filenames
            if f and Path(f).is_file() and Path(f).suffix.lower() in _WALLPAPER_EXTS
        ]
        if not chosen:
            if filenames:
                self._set_status("Choose PNG, JPEG, or WebP wallpaper images")
            return
        persist_error = self._persist_extra_wallpapers(chosen)
        added_paths: List[Path] = []
        for wp in chosen:
            if self._add_gallery_tile(wp):
                added_paths.append(wp)
        if added_paths:
            threading.Thread(
                target=self._load_gallery_thumbnails,
                args=(list(added_paths),),
                daemon=True,
            ).start()
        self._select_wallpaper(chosen[0])
        if persist_error:
            self._set_status(
                f"Added {len(chosen)} wallpaper(s), but could not save the gallery",
                persist_error,
            )
        else:
            self._set_status(f"Added {len(chosen)} wallpaper(s)")

    def _on_add_folder_clicked(self, _btn: "Gtk.Button") -> None:
        if self._busy:
            return
        dialog = Gtk.FileChooserDialog(
            title="Add Wallpaper Folder",
            parent=self.window,
            action=Gtk.FileChooserAction.SELECT_FOLDER,
        )
        dialog.add_buttons(
            Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL,
            Gtk.STOCK_OPEN, Gtk.ResponseType.OK,
        )
        try:
            response = dialog.run()
            filename = (
                dialog.get_filename() if response == Gtk.ResponseType.OK else None
            )
        finally:
            dialog.destroy()
        if not filename:
            return
        folder = Path(filename)
        if not folder.is_dir():
            return
        config_error: Optional[str] = None
        if hasattr(self.config, "wallpaper_dirs"):
            dirs = getattr(self.config, "wallpaper_dirs", None)
            if not isinstance(dirs, list):
                dirs = []
                try:
                    setattr(self.config, "wallpaper_dirs", dirs)
                except Exception:
                    dirs = None
            if dirs is not None:
                try:
                    resolved_folder = str(folder.expanduser().resolve())
                except Exception:
                    resolved_folder = str(folder)
                existing_dirs = set()
                for item in dirs:
                    try:
                        existing_dirs.add(str(Path(str(item)).expanduser().resolve()))
                    except Exception:
                        existing_dirs.add(str(item))
                if resolved_folder not in existing_dirs:
                    dirs.append(resolved_folder)
                    try:
                        self.config.save(self.paths.config_file)
                    except Exception as exc:
                        config_error = str(exc)
        found_images: List[Path] = []
        for root, _, files in os.walk(folder):
            for fname in sorted(files):
                cand = Path(root) / fname
                if cand.suffix.lower() in _WALLPAPER_EXTS and cand.is_file():
                    found_images.append(cand)
        new_paths: List[Path] = []
        for wp in found_images:
            if self._add_gallery_tile(wp):
                new_paths.append(wp)
        if new_paths:
            threading.Thread(
                target=self._load_gallery_thumbnails,
                args=(list(new_paths),),
                daemon=True,
            ).start()
            if self.current_wallpaper is None:
                self._select_wallpaper(new_paths[0])
        message = f"Added folder '{folder.name}' ({len(new_paths)} new wallpaper(s))"
        if config_error:
            self._set_status(f"{message}, but could not save the folder", config_error)
        else:
            self._set_status(message)

    def _on_choose_wallpaper(self, _btn: "Gtk.Button") -> None:
        dialog = Gtk.FileChooserDialog(
            title="Select Wallpaper Image",
            parent=self.window,
            action=Gtk.FileChooserAction.OPEN,
        )
        dialog.add_buttons(
            Gtk.STOCK_CANCEL, Gtk.ResponseType.CANCEL,
            Gtk.STOCK_OPEN, Gtk.ResponseType.OK,
        )
        filt = Gtk.FileFilter()
        filt.set_name("Images (PNG, JPG, WebP)")
        for pat in ("*.png", "*.jpg", "*.jpeg", "*.webp", "*.PNG", "*.JPG", "*.JPEG", "*.WEBP"):
            filt.add_pattern(pat)
        dialog.add_filter(filt)
        try:
            response = dialog.run()
            chosen = Path(dialog.get_filename()) if response == Gtk.ResponseType.OK else None
        finally:
            dialog.destroy()
        if chosen is not None:
            if not chosen.is_file() or chosen.suffix.lower() not in _WALLPAPER_EXTS:
                self._set_status("Choose a PNG, JPEG, or WebP wallpaper image")
                return
            persist_error: Optional[str] = None
            if self._add_gallery_tile(chosen):
                persist_error = self._persist_extra_wallpapers([chosen])
                threading.Thread(
                    target=self._load_gallery_thumbnails,
                    args=([chosen],),
                    daemon=True,
                ).start()
            self._select_wallpaper(chosen)
            if persist_error:
                self._set_status(
                    "Wallpaper selected, but could not save it to the gallery",
                    persist_error,
                )

    def _on_gallery_tile_activated(self, _widget: "Gtk.Button", wp: Path) -> None:
        if not self._busy:
            self._select_wallpaper(wp)

    def _on_param_changed(self, _widget: object, *_args: object) -> None:
        if self._param_guard:
            return
        self._schedule_recompute()

    def _show_error_dialog(self, title: str, detail: str) -> None:
        if self._destroyed or not detail:
            return
        dialog = Gtk.MessageDialog(
            transient_for=self.window,
            modal=True,
            message_type=Gtk.MessageType.ERROR,
            buttons=Gtk.ButtonsType.CLOSE,
            text=title,
        )
        dialog.format_secondary_text(detail)
        try:
            dialog.run()
        finally:
            dialog.destroy()

    def _failed_target_details(self, report: object) -> Tuple[List[str], str]:
        names: List[str] = []
        details: List[str] = []
        for result in getattr(report, "results", None) or []:
            if getattr(result, "status", "") == "failed":
                name = str(getattr(result, "name", "unknown"))
                message = str(getattr(result, "message", "") or "failed")
                names.append(name)
                details.append(f"{name}: {message}")
        return names, "\n".join(details)

    def _collect_and_save_config(self) -> Tuple[float, str, Optional[str]]:
        for key, cb in self.target_checks.items():
            self.config.targets[key] = cb.get_active()
        self.config.mode = self._selected_mode()
        self.config.extract_mode = self.extract_combo.get_active_text() or "auto"
        self.config.surface_tint = float(self.tint_scale.get_value())
        self.config.saturation = float(self.sat_scale.get_value())
        hue_shift = float(self.hue_scale.get_value())
        if hasattr(self.config, "hue_shift"):
            setattr(self.config, "hue_shift", hue_shift)
        selected_base = self._selected_icon_base()
        if hasattr(self.config, "icon_base"):
            setattr(self.config, "icon_base", selected_base)
        config_error: Optional[str] = None
        try:
            self.config.save(self.paths.config_file)
        except Exception as exc:
            config_error = str(exc)
        return hue_shift, selected_base, config_error

    def _on_apply_clicked(self, _btn: "Gtk.Button") -> None:
        if self.current_wallpaper is None:
            self._set_status("Select a wallpaper first")
            return
        hue_shift, selected_base, config_error = self._collect_and_save_config()

        self._set_busy(True)
        if config_error:
            self._set_status(
                "Applying theme across Linux Mint...",
                f"Config save failed: {config_error}",
            )
        else:
            self._set_status("Applying theme across Linux Mint...")
        wp = self.current_wallpaper
        acc_ov = self._selected_accent_override()
        mode = self.config.mode
        extract_mode = self.config.extract_mode
        surface_tint = self.config.surface_tint
        saturation = self.config.saturation

        def _worker() -> None:
            started = time.perf_counter()
            try:
                kwargs: Dict[str, Any] = {
                    "wallpaper": wp,
                    "mode": mode,
                    "extract_mode": extract_mode,
                    "surface_tint": surface_tint,
                    "saturation": saturation,
                    "accent_override": acc_ov,
                }
                if _supports_kwarg(self.engine.apply, "hue_shift"):
                    kwargs["hue_shift"] = hue_shift
                if _supports_kwarg(self.engine.apply, "icon_base"):
                    kwargs["icon_base"] = selected_base
                report = self.engine.apply(**kwargs)
            except Exception as exc:
                GLib.idle_add(self._on_apply_error, str(exc), config_error)
                return
            elapsed_sec = time.perf_counter() - started
            GLib.idle_add(self._on_apply_done, report, elapsed_sec, config_error)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_apply_done(
        self,
        report: object,
        elapsed_sec: Optional[float] = None,
        config_error: Optional[str] = None,
    ) -> bool:
        if self._destroyed:
            return False
        try:
            self._set_busy(False)
            theme_name = getattr(report, "theme_name", "theme")
            pal = getattr(report, "palette", None)
            accent = getattr(pal, "accent", "") if pal is not None else ""
            failed_names, failed_detail = self._failed_target_details(report)
            if bool(getattr(report, "ok", True)) and not failed_names:
                message = f"Applied {theme_name}"
                if accent:
                    message += f" ({accent})"
                if elapsed_sec is not None:
                    message += f" in {elapsed_sec:.1f}s"
                tooltip: Optional[str] = None
                if config_error:
                    message += " · config not saved"
                    tooltip = f"Config save failed: {config_error}"
                self._set_status(message, tooltip)
            else:
                names = ", ".join(failed_names) if failed_names else "unknown target"
                tooltip = failed_detail or "One or more targets failed"
                if config_error:
                    tooltip += f"\nConfig save failed: {config_error}"
                self._set_status(f"Apply failed: {names}", tooltip)
                self._show_error_dialog("Pigmint could not apply every target", tooltip)
            self._update_undo_sensitivity()
        except Exception as exc:
            try:
                self._set_busy(False)
                self._set_status(f"Apply finished with UI error: {exc}")
            except Exception:
                pass
        return False

    def _on_apply_error(
        self, message: str, config_error: Optional[str] = None
    ) -> bool:
        if self._destroyed:
            return False
        try:
            self._set_busy(False)
            tooltip = message
            if config_error:
                tooltip = f"{message}\nConfig save failed: {config_error}"
            self._set_status(f"Apply failed: {message}", tooltip)
            self._show_error_dialog("Pigmint could not apply the theme", tooltip)
            self._update_undo_sensitivity()
        except Exception as exc:
            try:
                self._set_busy(False)
                self._set_status(f"Apply failed: {message} ({exc})")
            except Exception:
                pass
        return False

    def _on_undo_clicked(self, _btn: "Gtk.Button") -> None:
        self._set_busy(True)
        self._set_status("Reverting to previous theme...")

        def _worker() -> None:
            try:
                report = self.engine.undo()
            except Exception as exc:
                GLib.idle_add(self._on_undo_error, str(exc))
                return
            GLib.idle_add(self._on_undo_done, report)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_undo_done(self, report: object) -> bool:
        if self._destroyed:
            return False
        try:
            self._set_busy(False)
            if report is None:
                self._set_status("Nothing to undo")
            else:
                self._sync_controls_from_state(report)
                pal = getattr(report, "palette", None)
                accent = getattr(pal, "accent", "") if pal is not None else ""
                theme_name = getattr(report, "theme_name", "previous theme")
                failed_names, failed_detail = self._failed_target_details(report)
                if bool(getattr(report, "ok", True)) and not failed_names:
                    message = f"Undid to {theme_name}"
                    if accent:
                        message += f" ({accent})"
                    self._set_status(message)
                else:
                    names = ", ".join(failed_names) if failed_names else "unknown target"
                    self._set_status(
                        f"Undo failed: {names}",
                        failed_detail or "One or more targets failed",
                    )
            self._update_undo_sensitivity()
        except Exception as exc:
            try:
                self._set_busy(False)
                self._set_status(f"Undo finished with UI error: {exc}")
            except Exception:
                pass
        return False

    def _on_undo_error(self, message: str) -> bool:
        if self._destroyed:
            return False
        try:
            self._set_busy(False)
            self._set_status(f"Undo failed: {message}")
            self._update_undo_sensitivity()
        except Exception as exc:
            try:
                self._set_busy(False)
                self._set_status(f"Undo failed: {message} ({exc})")
            except Exception:
                pass
        return False

    def _on_reset_clicked(self, _btn: "Gtk.Button") -> None:
        dialog = Gtk.MessageDialog(
            transient_for=self.window,
            modal=True,
            message_type=Gtk.MessageType.QUESTION,
            buttons=Gtk.ButtonsType.OK_CANCEL,
            text="Restore original Linux Mint defaults and remove Pigmint themes?",
        )
        try:
            response = dialog.run()
        finally:
            dialog.destroy()
        if response != Gtk.ResponseType.OK:
            return

        self._set_busy(True)
        self._set_status("Restoring Mint defaults...")

        def _worker() -> None:
            try:
                res = self.engine.reset()
            except Exception as exc:
                GLib.idle_add(self._on_reset_error, str(exc))
                return
            GLib.idle_add(self._on_reset_done, res)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_reset_done(self, res: object) -> bool:
        if self._destroyed:
            return False
        try:
            self._set_busy(False)
            data = res if isinstance(res, dict) else {}
            restored = data.get("restored_keys") or []
            failures = data.get("restore_failures") or []
            if failures:
                detail = "Could not restore:\n" + "\n".join(str(f) for f in failures)
                self._set_status(
                    f"Reset completed with {len(failures)} restore failure(s)",
                    detail,
                )
            else:
                self._clear_palette_preview()
                state = load_state(self.paths)
                restored_wp = state.get("reset_wallpaper")
                if isinstance(restored_wp, str) and Path(restored_wp).is_file():
                    self._load_wallpaper_preview(Path(restored_wp))
                    self._recompute_palette()
                else:
                    self.current_wallpaper = None
                    self._preview_pixbuf = None
                    self.path_label.set_text("No wallpaper selected")
                    self.path_label.set_tooltip_text(None)
                    self._update_active_tile(None)
                    self.preview_area.queue_draw()
                self._set_status(
                    f"Reset complete ({len(restored)} settings restored)"
                )
            self._update_undo_sensitivity()
        except Exception as exc:
            try:
                self._set_busy(False)
                self._set_status(f"Reset finished with UI error: {exc}")
            except Exception:
                pass
        return False

    def _on_reset_error(self, message: str) -> bool:
        if self._destroyed:
            return False
        try:
            self._set_busy(False)
            self._set_status(f"Reset failed: {message}")
            self._update_undo_sensitivity()
        except Exception:
            pass
        return False

    def _on_watch_toggled(self, switch: "Gtk.Switch", _pspec: object) -> None:
        if self._watch_guard or self._watch_busy:
            return
        desired = bool(switch.get_active())
        self._watch_busy = True
        switch.set_sensitive(False)
        self._set_status("Starting auto-watch…" if desired else "Stopping auto-watch…")

        def _worker() -> None:
            error: Optional[str] = None
            try:
                if desired:
                    if callable(_set_watcher_autostart):
                        _set_watcher_autostart(self.paths, True)
                    started = False
                    if callable(_start_watcher_background):
                        result = _start_watcher_background(self.paths)
                        if isinstance(result, subprocess.Popen):
                            self._watch_proc = result
                            started = result.poll() is None
                        else:
                            started = bool(result)
                    else:
                        self._watch_proc = subprocess.Popen(
                            [sys.executable, "-m", "pigmint", "watch"],
                            stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                            start_new_session=True,
                        )
                        started = True
                    if not started and not is_watcher_running(self.paths):
                        raise RuntimeError("the watcher process did not start")
                else:
                    if callable(_set_watcher_autostart):
                        _set_watcher_autostart(self.paths, False)
                    if self._watch_proc is not None and self._watch_proc.poll() is None:
                        self._watch_proc.terminate()
                    self._watch_proc = None
                    if callable(_stop_watcher):
                        _stop_watcher(self.paths)
                    if is_watcher_running(self.paths):
                        raise RuntimeError("the external watcher is still running")
            except Exception as exc:
                error = str(exc)
                if callable(_set_watcher_autostart):
                    try:
                        _set_watcher_autostart(self.paths, not desired)
                    except Exception:
                        pass
            GLib.idle_add(self._on_watch_toggle_done, switch, desired, error)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_watch_toggle_done(
        self,
        switch: "Gtk.Switch",
        desired: bool,
        error: Optional[str],
    ) -> bool:
        self._watch_busy = False
        if self._destroyed:
            return False
        switch.set_sensitive(not self._busy)
        if error is not None:
            self._watch_guard = True
            try:
                switch.set_active(not desired)
            finally:
                self._watch_guard = False
            action = "start" if desired else "stop"
            self._set_status(f"Could not {action} auto-watch: {error}", error)
        elif desired:
            self._external_watcher = True
            self._set_status("Auto-watch active — listens for desktop wallpaper changes")
        else:
            self._external_watcher = False
            self._set_status("Auto-watch stopped")
        return False

    def _on_delete_event(self, _widget: object, _event: object) -> bool:
        if self._busy or self._watch_busy:
            self._set_status(
                "Please wait for the current operation to finish before closing Pigmint"
            )
            return True
        return False

    def _on_destroy(self, _widget: object) -> None:
        self._destroyed = True
        self._extract_gen += 1
        with self._extract_lock:
            self._extract_pending = None
        self._cancel_recompute_timer()
        try:
            Gtk.main_quit()
        except Exception:
            pass

    def show(self) -> None:
        self.window.show_all()


def main() -> int:
    if Gtk is None:
        print(
            f"GTK3 bindings (python3-gi / gir1.2-gtk-3.0) unavailable: {_GTK_IMPORT_ERROR}",
            file=sys.stderr,
        )
        return 1
    win = PigmintWindow()
    win.show()
    Gtk.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
