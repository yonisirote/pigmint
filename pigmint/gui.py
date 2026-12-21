"""Native GTK3 studio GUI for Pigmint (Aether-inspired live theme designer for Linux Mint)."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
from pathlib import Path
from typing import Dict, List, Optional

from pigmint.config import DEFAULT_TARGETS, PigmintConfig
from pigmint.engine import PigmintEngine
from pigmint.palette import EXTRACT_MODES, Palette
from pigmint.state import PigmintPaths, load_state
from pigmint.watcher import is_watcher_running

try:
    import gi

    gi.require_version("Gtk", "3.0")
    gi.require_version("Gdk", "3.0")
    gi.require_version("GdkPixbuf", "2.0")
    from gi.repository import Gdk, GdkPixbuf, GLib, Gtk
except (ImportError, ValueError) as exc:  # pragma: no cover - verified inside Mint container
    Gtk = None  # type: ignore[assignment]
    _GTK_IMPORT_ERROR: Optional[Exception] = exc
else:
    _GTK_IMPORT_ERROR = None


def _discover_wallpapers(home: Path) -> List[Path]:
    exts = {".jpg", ".jpeg", ".png", ".webp"}
    found: List[Path] = []
    seen: set[Path] = set()
    search_dirs = [
        home / "Pictures",
        home / "Pictures" / "Wallpapers",
        Path("/usr/share/backgrounds"),
    ]
    for base in search_dirs:
        if not base.is_dir():
            continue
        for root, _, files in os.walk(base):
            for fname in sorted(files):
                if Path(fname).suffix.lower() in exts:
                    cand = Path(root) / fname
                    resolved = cand.resolve()
                    if resolved in seen:
                        continue
                    seen.add(resolved)
                    found.append(cand)
                    if len(found) >= 36:
                        return found
    return found


def _create_swatch_css_provider(palette: Palette) -> "Gtk.CssProvider":
    provider = Gtk.CssProvider()
    css = f"""
    .pigmint-window {{
        background-color: {palette.window_bg};
        color: {palette.foreground};
    }}
    .pigmint-card {{
        background-color: {palette.card_bg};
        border: 1px solid {palette.border};
        border-radius: 8px;
        padding: 10px;
    }}
    .pigmint-accent-btn {{
        background-image: none;
        background-color: {palette.accent};
        color: {palette.on_accent};
        border: 1px solid {palette.accent_active};
        border-radius: 6px;
        font-weight: bold;
    }}
    .pigmint-accent-btn:hover {{
        background-image: none;
        background-color: {palette.accent_hover};
    }}
    switch:checked {{
        background-image: none;
        background-color: {palette.accent};
    }}
    scale highlight {{
        background-image: none;
        background-color: {palette.accent};
    }}
    checkbutton check:checked, radiobutton radio:checked {{
        background-image: none;
        background-color: {palette.accent};
        border-color: {palette.accent};
        color: {palette.on_accent};
    }}
    """
    provider.load_from_data(css.encode("utf-8"))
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
        self._css_provider: Optional[Gtk.CssProvider] = None

        if self.current_wallpaper is None:
            state = load_state(self.paths)
            if state.get("wallpaper") and Path(str(state["wallpaper"])).is_file():
                self.current_wallpaper = Path(str(state["wallpaper"]))
            else:
                discovered = _discover_wallpapers(self.paths.home)
                if discovered:
                    self.current_wallpaper = discovered[0]

        self.window = Gtk.Window(title="Pigmint — Linux Mint Wallpaper Theme Studio")
        self.window.set_default_size(940, 620)
        self.window.set_border_width(12)
        self.window.get_style_context().add_class("pigmint-window")
        self.window.connect("destroy", self._on_destroy)

        root = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)
        self.window.add(root)

        # Left pane: wallpaper picker + preview + quick gallery
        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        left.set_size_request(370, -1)
        root.pack_start(left, False, False, 0)

        picker_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        choose_btn = Gtk.Button(label="Choose Wallpaper…")
        choose_btn.connect("clicked", self._on_choose_wallpaper)
        picker_row.pack_start(choose_btn, True, True, 0)
        self.path_label = Gtk.Label(label="No wallpaper selected")
        self.path_label.set_ellipsize(3)  # PANGO_ELLIPSIZE_END
        self.path_label.set_xalign(0.0)
        picker_row.pack_start(self.path_label, True, True, 0)
        left.pack_start(picker_row, False, False, 0)

        preview_frame = Gtk.Frame()
        preview_frame.get_style_context().add_class("pigmint-card")
        self.preview_image = Gtk.Image()
        self.preview_image.set_size_request(350, 220)
        preview_frame.add(self.preview_image)
        left.pack_start(preview_frame, False, False, 0)

        gallery_lbl = Gtk.Label(label="System & Pictures Wallpapers")
        gallery_lbl.set_xalign(0.0)
        left.pack_start(gallery_lbl, False, False, 0)

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.gallery_flow = Gtk.FlowBox()
        self.gallery_flow.set_max_children_per_line(3)
        self.gallery_flow.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.gallery_flow.connect("child-activated", self._on_gallery_selected)
        scroll.add(self.gallery_flow)
        left.pack_start(scroll, True, True, 0)

        # Right pane: controls, live palette swatches, targets, actions
        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        root.pack_start(right, True, True, 0)

        # Controls grid
        grid = Gtk.Grid(column_spacing=12, row_spacing=8)
        right.pack_start(grid, False, False, 0)

        grid.attach(Gtk.Label(label="Appearance Mode:", xalign=0.0), 0, 0, 1, 1)
        mode_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.rb_auto = Gtk.RadioButton.new_with_label_from_widget(None, "Auto")
        self.rb_dark = Gtk.RadioButton.new_with_label_from_widget(self.rb_auto, "Dark")
        self.rb_light = Gtk.RadioButton.new_with_label_from_widget(self.rb_auto, "Light")
        for val, rb in (("auto", self.rb_auto), ("dark", self.rb_dark), ("light", self.rb_light)):
            if self.config.mode == val:
                rb.set_active(True)
            rb.connect("toggled", self._on_param_changed)
            mode_box.pack_start(rb, False, False, 0)
        grid.attach(mode_box, 1, 0, 1, 1)

        grid.attach(Gtk.Label(label="Extraction Mode:", xalign=0.0), 0, 1, 1, 1)
        self.extract_combo = Gtk.ComboBoxText()
        for idx, em in enumerate(EXTRACT_MODES):
            self.extract_combo.append_text(em)
            if em == self.config.extract_mode:
                self.extract_combo.set_active(idx)
        self.extract_combo.connect("changed", self._on_param_changed)
        grid.attach(self.extract_combo, 1, 1, 1, 1)

        grid.attach(Gtk.Label(label="Surface Tint:", xalign=0.0), 0, 2, 1, 1)
        self.tint_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0.0, 1.0, 0.05)
        self.tint_scale.set_value(self.config.surface_tint)
        self.tint_scale.set_hexpand(True)
        self.tint_scale.connect("value-changed", self._on_param_changed)
        grid.attach(self.tint_scale, 1, 2, 1, 1)

        grid.attach(Gtk.Label(label="Saturation:", xalign=0.0), 0, 3, 1, 1)
        self.sat_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0.3, 1.7, 0.05)
        self.sat_scale.set_value(self.config.saturation)
        self.sat_scale.set_hexpand(True)
        self.sat_scale.connect("value-changed", self._on_param_changed)
        grid.attach(self.sat_scale, 1, 3, 1, 1)

        grid.attach(Gtk.Label(label="Accent Override:", xalign=0.0), 0, 4, 1, 1)
        acc_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.override_check = Gtk.CheckButton(label="Custom")
        self.override_check.connect("toggled", self._on_param_changed)
        self.accent_btn = Gtk.ColorButton()
        self.accent_btn.connect("color-set", self._on_param_changed)
        acc_box.pack_start(self.override_check, False, False, 0)
        acc_box.pack_start(self.accent_btn, False, False, 0)
        grid.attach(acc_box, 1, 4, 1, 1)

        # Live Swatch Grid
        swatch_frame = Gtk.Frame(label="Extracted Palette & WCAG Contrast")
        swatch_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        swatch_box.set_border_width(8)
        swatch_frame.add(swatch_box)
        self.swatch_row = Gtk.FlowBox()
        self.swatch_row.set_max_children_per_line(6)
        self.swatch_row.set_selection_mode(Gtk.SelectionMode.NONE)
        swatch_box.pack_start(self.swatch_row, False, False, 0)
        self.contrast_label = Gtk.Label(label="Select a wallpaper to preview colors")
        self.contrast_label.set_xalign(0.0)
        swatch_box.pack_start(self.contrast_label, False, False, 0)
        right.pack_start(swatch_frame, False, False, 0)

        # Targets checkboxes
        targets_frame = Gtk.Frame(label="System Targets")
        targets_grid = Gtk.Grid(column_spacing=14, row_spacing=6)
        targets_grid.set_border_width(8)
        targets_frame.add(targets_grid)
        self.target_checks: Dict[str, Gtk.CheckButton] = {}
        labels = {
            "wallpaper": "Desktop Wallpaper",
            "cinnamon_gtk": "Cinnamon & GTK3/4",
            "icons": "Folder Icons",
            "xed": "Xed Editor",
            "terminals": "Ghostty / GNOME Term / PTYs",
            "firefox": "Firefox",
            "chromium": "Helium / Chromium / Chrome",
            "vscode": "VS Code",
            "apps": "btop / Qt / Custom",
        }
        for i, key in enumerate(DEFAULT_TARGETS.keys()):
            cb = Gtk.CheckButton(label=labels.get(key, key))
            cb.set_active(self.config.targets.get(key, True))
            self.target_checks[key] = cb
            targets_grid.attach(cb, i % 3, i // 3, 1, 1)
        right.pack_start(targets_frame, False, False, 0)

        # Watcher toggle & Action buttons
        bottom_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        right.pack_end(bottom_bar, False, False, 0)

        watch_lbl = Gtk.Label(label="Auto-Watch Wallpaper")
        self.watch_switch = Gtk.Switch()
        self._external_watcher = is_watcher_running(self.paths)
        if self._external_watcher:
            self.watch_switch.set_active(True)
        self.watch_switch.connect("notify::active", self._on_watch_toggled)
        bottom_bar.pack_start(watch_lbl, False, False, 0)
        bottom_bar.pack_start(self.watch_switch, False, False, 0)

        self.status_label = Gtk.Label(label="Ready")
        self.status_label.set_xalign(0.0)
        self.status_label.set_ellipsize(3)
        bottom_bar.pack_start(self.status_label, True, True, 0)

        reset_btn = Gtk.Button(label="Reset Mint Default")
        reset_btn.connect("clicked", self._on_reset_clicked)
        bottom_bar.pack_end(reset_btn, False, False, 0)

        self.apply_btn = Gtk.Button(label="Apply Theme to Mint")
        self.apply_btn.get_style_context().add_class("suggested-action")
        self.apply_btn.get_style_context().add_class("pigmint-accent-btn")
        self.apply_btn.connect("clicked", self._on_apply_clicked)
        bottom_bar.pack_end(self.apply_btn, False, False, 0)

        self._populate_gallery()
        if self.current_wallpaper is not None:
            self._load_wallpaper_preview(self.current_wallpaper)
            self._recompute_palette()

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

    def _populate_gallery(self) -> None:
        for wp in _discover_wallpapers(self.paths.home)[:12]:
            try:
                pb = GdkPixbuf.Pixbuf.new_from_file_at_scale(str(wp), 100, 64, True)
            except Exception:
                continue
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            img = Gtk.Image.new_from_pixbuf(pb)
            lbl = Gtk.Label(label=wp.name)
            lbl.set_max_width_chars(14)
            lbl.set_ellipsize(3)
            box.pack_start(img, False, False, 0)
            box.pack_start(lbl, False, False, 0)
            box._pigmint_path = wp  # type: ignore[attr-defined]
            self.gallery_flow.add(box)

    def _load_wallpaper_preview(self, path: Path) -> None:
        self.current_wallpaper = path
        self.path_label.set_text(path.name)
        try:
            pb = GdkPixbuf.Pixbuf.new_from_file_at_scale(str(path), 340, 210, True)
            self.preview_image.set_from_pixbuf(pb)
        except Exception:
            pass

    def _recompute_palette(self) -> None:
        if self.current_wallpaper is None or not self.current_wallpaper.is_file():
            return
        try:
            self.palette = self.engine.extract(
                self.current_wallpaper,
                mode=self._selected_mode(),
                extract_mode=self.extract_combo.get_active_text() or "auto",
                surface_tint=float(self.tint_scale.get_value()),
                saturation=float(self.sat_scale.get_value()),
                accent_override=self._selected_accent_override(),
            )
            self._render_swatches(self.palette)
        except Exception as exc:
            self.status_label.set_text(f"Error: {exc}")

    def _render_swatches(self, pal: Palette) -> None:
        for child in self.swatch_row.get_children():
            self.swatch_row.remove(child)

        tokens = [
            ("Accent", pal.accent),
            ("Secondary", pal.secondary),
            ("Bg", pal.background),
            ("Panel", pal.panel_bg),
            ("Fg", pal.foreground),
            ("Folder", pal.folder_body),
            ("Red", pal.red),
            ("Green", pal.green),
            ("Yellow", pal.yellow),
            ("Blue", pal.blue),
            ("Magenta", pal.magenta),
            ("Cyan", pal.cyan),
        ]
        for label, color_hex in tokens:
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            da = Gtk.DrawingArea()
            da.set_size_request(54, 24)
            da.connect("draw", self._draw_swatch, color_hex)
            lbl = Gtk.Label(label=f"{label}\n{color_hex}")
            lbl.set_justify(Gtk.Justification.CENTER)
            box.pack_start(da, False, False, 0)
            box.pack_start(lbl, False, False, 0)
            self.swatch_row.add(box)

        self.swatch_row.show_all()
        aa = "AAA" if pal.fg_bg_contrast >= 7.0 else "AA"
        self.contrast_label.set_text(
            f"Mode: {pal.mode.upper()} | fg/bg: {pal.fg_bg_contrast:.2f}:1 ({aa}) | "
            f"on-accent/accent: {pal.on_accent_contrast:.2f}:1"
        )

        # Live-theme the Pigmint studio window itself!
        screen = Gdk.Screen.get_default()
        if screen is not None:
            if self._css_provider is not None:
                Gtk.StyleContext.remove_provider_for_screen(screen, self._css_provider)
            self._css_provider = _create_swatch_css_provider(pal)
            Gtk.StyleContext.add_provider_for_screen(
                screen, self._css_provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
            )

    @staticmethod
    def _draw_swatch(_widget: "Gtk.Widget", cr: object, hex_color: str) -> bool:
        from pigmint.oklab import hex_to_rgb

        r, g, b = hex_to_rgb(hex_color)
        cr.set_source_rgb(r / 255.0, g / 255.0, b / 255.0)  # type: ignore[attr-defined]
        cr.rectangle(0, 0, 54, 24)  # type: ignore[attr-defined]
        cr.fill()  # type: ignore[attr-defined]
        return False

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
        for pat in ("*.png", "*.jpg", "*.jpeg", "*.webp", "*.PNG", "*.JPG", "*.JPEG"):
            filt.add_pattern(pat)
        dialog.add_filter(filt)
        if dialog.run() == Gtk.ResponseType.OK:
            chosen = Path(dialog.get_filename())
            self._load_wallpaper_preview(chosen)
            self._recompute_palette()
        dialog.destroy()

    def _on_gallery_selected(self, _flow: "Gtk.FlowBox", child: "Gtk.FlowBoxChild") -> None:
        inner = child.get_child()
        wp = getattr(inner, "_pigmint_path", None)
        if isinstance(wp, Path):
            self._load_wallpaper_preview(wp)
            self._recompute_palette()

    def _on_param_changed(self, _widget: object, *_args: object) -> None:
        self._recompute_palette()

    def _on_apply_clicked(self, _btn: "Gtk.Button") -> None:
        if self.current_wallpaper is None:
            return
        for key, cb in self.target_checks.items():
            self.config.targets[key] = cb.get_active()
        self.config.mode = self._selected_mode()
        self.config.extract_mode = self.extract_combo.get_active_text() or "auto"
        self.config.surface_tint = float(self.tint_scale.get_value())
        self.config.saturation = float(self.sat_scale.get_value())
        self.config.save(self.paths.config_file)

        self.apply_btn.set_sensitive(False)
        self.status_label.set_text("Applying theme across Linux Mint...")
        wp = self.current_wallpaper
        acc_ov = self._selected_accent_override()

        def _worker() -> None:
            try:
                report = self.engine.apply(
                    wallpaper=wp,
                    mode=self.config.mode,
                    extract_mode=self.config.extract_mode,
                    surface_tint=self.config.surface_tint,
                    saturation=self.config.saturation,
                    accent_override=acc_ov,
                )
            except Exception as exc:
                GLib.idle_add(self._on_apply_error, str(exc))
                return
            GLib.idle_add(self._on_apply_done, report)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_apply_done(self, report: object) -> bool:
        self.apply_btn.set_sensitive(True)
        self.status_label.set_text(
            f"Applied {report.theme_name} ({report.palette.accent})"  # type: ignore[attr-defined]
        )
        return False

    def _on_apply_error(self, message: str) -> bool:
        self.apply_btn.set_sensitive(True)
        self.status_label.set_text(f"Apply failed: {message}")
        return False

    def _on_reset_clicked(self, _btn: "Gtk.Button") -> None:
        self.status_label.set_text("Restoring Mint defaults...")
        try:
            res = self.engine.reset()
            self.status_label.set_text(f"Reset complete ({len(res['restored_keys'])} settings restored)")
        except Exception as exc:
            self.status_label.set_text(f"Reset failed: {exc}")

    def _on_watch_toggled(self, switch: "Gtk.Switch", _pspec: object) -> None:
        if switch.get_active():
            if is_watcher_running(self.paths):
                self.status_label.set_text("Auto-watch already running")
                return
            if self._watch_proc is None or self._watch_proc.poll() is not None:
                self._watch_proc = subprocess.Popen(
                    [sys.executable, "-m", "pigmint", "watch"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                self.status_label.set_text("Auto-watch active")
        else:
            if self._watch_proc is not None and self._watch_proc.poll() is None:
                self._watch_proc.terminate()
                self._watch_proc = None
                self.status_label.set_text("Auto-watch stopped")
            elif is_watcher_running(self.paths):
                self.status_label.set_text("Background watcher is managed by systemd/autostart")

    def _on_destroy(self, _widget: object) -> None:
        if self._watch_proc is not None and self._watch_proc.poll() is None:
            self._watch_proc.terminate()
        Gtk.main_quit()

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
