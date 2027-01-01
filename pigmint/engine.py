"""Core Pigmint orchestrator: extraction, parallel target application, backup, history, and reset."""

from __future__ import annotations

import inspect
import json
import os
import random
import re
import shutil
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Tuple
from urllib.parse import unquote, urlparse

from pigmint.config import PigmintConfig
from pigmint.gsettings import GSettingsClient, SettingsBackend
from pigmint.palette import Palette, extract_palette
from pigmint.state import (
    PigmintPaths,
    acquire_lock,
    clear_backup,
    load_backup,
    load_history,
    load_state,
    next_generation,
    pop_previous_history,
    push_history,
    save_backup,
    save_state,
)
from pigmint.targets.antigravity import (
    apply_antigravity,
    cleanup_antigravity,
    snapshot_antigravity,
)
from pigmint.targets.apps import (
    apply_apps,
    apply_vscode,
    cleanup_apps,
    cleanup_vscode,
    run_user_hooks,
    snapshot_apps,
    snapshot_vscode_themes,
)
from pigmint.targets.base import TargetContext, TargetResult, atomic_write_text, remove_marked_block
from pigmint.targets.browsers import (
    apply_chromium,
    apply_firefox,
    cleanup_chromium,
    cleanup_firefox,
    snapshot_chromium_preferences,
)
from pigmint.targets.cinnamon_gtk import (
    apply_cinnamon_gtk,
    cleanup_gtk_settings,
    snapshot_gtk_settings,
)
from pigmint.targets.icons import apply_icons
from pigmint.targets.t3code import apply_t3code, cleanup_t3code, snapshot_t3code
from pigmint.targets.terminals import (
    apply_terminals,
    cleanup_ghostty,
    cleanup_terminals,
    resolve_gnome_terminal_target_uuid,
)
from pigmint.targets.wallpaper import apply_wallpaper
from pigmint.targets.xed import apply_xed, cleanup_xed
from pigmint.templates import render_named_template

_THEME_GEN_RE = re.compile(r"^Pigmint-\d+$")
_ICON_GEN_RE = re.compile(r"^Pigmint-Icons-\d+$")
_DEFAULT_GT_FALLBACK_UUID = "b1dcc9dd-5262-4d8d-a863-c897e6d979b9"
_SYSTEM_BACKGROUNDS_DIR = Path("/usr/share/backgrounds")


def _wallpaper_mtime_ns(path_str: str) -> Optional[int]:
    try:
        return Path(path_str).expanduser().resolve().stat().st_mtime_ns
    except OSError:
        return None


def _uri_to_local_path(raw: Optional[str]) -> Optional[str]:
    if not raw:
        return None
    text = raw.strip().strip("'\"")
    if text.startswith("file://"):
        text = unquote(urlparse(text).path)
    if not text.startswith("/"):
        return None
    try:
        return str(Path(text).expanduser().resolve())
    except OSError:
        return text

TARGET_ORDER: Tuple[str, ...] = (
    "wallpaper",
    "cinnamon_gtk",
    "icons",
    "xed",
    "terminals",
    "firefox",
    "chromium",
    "vscode",
    "t3code",
    "antigravity",
    "apps",
)


@dataclass
class ApplyReport:
    """Summary returned by PigmintEngine.apply()."""

    palette: Palette
    theme_name: str
    icon_theme_name: str
    results: List[TargetResult] = field(default_factory=list)
    dry_run: bool = False
    skipped: bool = False

    @property
    def ok(self) -> bool:
        return all(r.status != "failed" for r in self.results)


def _matches_recorded_signature(
    sig: Tuple[str, int],
    recorded_path: object,
    recorded_mtime: object,
) -> bool:
    if not isinstance(recorded_path, str) or not recorded_path:
        return False
    try:
        resolved_rec = str(Path(recorded_path).expanduser().resolve())
    except OSError:
        resolved_rec = recorded_path
    if resolved_rec != sig[0]:
        return False
    if recorded_mtime is None:
        return True
    try:
        return int(recorded_mtime) == sig[1]
    except (TypeError, ValueError):
        return True


class _SynchronizedSettingsBackend:
    """Thread-safe wrapper around SettingsBackend to serialize concurrent dconf/gsettings writes."""

    def __init__(self, inner: SettingsBackend) -> None:
        self._inner = inner
        self._lock = threading.Lock()

    def has_schema(self, schema: str) -> bool:
        with self._lock:
            return self._inner.has_schema(schema)

    def get(self, schema: str, key: str) -> Optional[str]:
        with self._lock:
            return self._inner.get(schema, key)

    def set(self, schema: str, key: str, value: str) -> bool:
        with self._lock:
            return self._inner.set(schema, key, value)

    def dconf_read(self, path: str) -> Optional[str]:
        with self._lock:
            return self._inner.dconf_read(path)

    def dconf_write(self, path: str, value: str) -> bool:
        with self._lock:
            return self._inner.dconf_write(path, value)

    def dconf_load(self, path_prefix: str, content: str) -> bool:
        with self._lock:
            return self._inner.dconf_load(path_prefix, content)

    def dconf_reset(self, path: str) -> bool:
        with self._lock:
            return self._inner.dconf_reset(path)


_TARGET_FUNCS: Dict[str, Callable[[TargetContext], TargetResult]] = {
    "wallpaper": apply_wallpaper,
    "cinnamon_gtk": apply_cinnamon_gtk,
    "icons": apply_icons,
    "xed": apply_xed,
    "terminals": apply_terminals,
    "firefox": apply_firefox,
    "chromium": apply_chromium,
    "vscode": apply_vscode,
    "t3code": apply_t3code,
    "antigravity": apply_antigravity,
    "apps": apply_apps,
}

_GSETTINGS_KEYS_TO_BACKUP = (
    ("org.cinnamon.desktop.background", "picture-uri"),
    ("org.cinnamon.desktop.background", "picture-options"),
    ("org.gnome.desktop.background", "picture-uri"),
    ("org.gnome.desktop.background", "picture-options"),
    ("org.cinnamon.theme", "name"),
    ("org.cinnamon.desktop.interface", "gtk-theme"),
    ("org.cinnamon.desktop.interface", "icon-theme"),
    ("org.cinnamon.desktop.wm.preferences", "theme"),
    ("org.gnome.desktop.interface", "gtk-theme"),
    ("org.gnome.desktop.interface", "icon-theme"),
    ("org.gnome.desktop.interface", "color-scheme"),
    ("org.x.apps.portal", "color-scheme"),
    ("org.x.editor.preferences.editor", "scheme"),
)

_GNOME_TERM_DCONF_KEYS = (
    "visible-name",
    "use-theme-colors",
    "background-color",
    "foreground-color",
    "cursor-colors-set",
    "cursor-background-color",
    "cursor-foreground-color",
    "highlight-colors-set",
    "highlight-background-color",
    "highlight-foreground-color",
    "palette",
)


class PigmintEngine:
    """High-level coordinator for extracting palettes, applying themes, and resetting Mint."""

    def __init__(
        self,
        paths: Optional[PigmintPaths] = None,
        config: Optional[PigmintConfig] = None,
        gsettings: Optional[SettingsBackend] = None,
        system_themes_dir: Path = Path("/usr/share/themes"),
        system_icons_dir: Path = Path("/usr/share/icons"),
    ) -> None:
        self.paths = paths or PigmintPaths.from_env()
        self.config = config or PigmintConfig.load(self.paths.config_file)
        self.gsettings: SettingsBackend = gsettings or GSettingsClient()
        self.system_themes_dir = system_themes_dir
        self.system_icons_dir = system_icons_dir

    def extract(
        self,
        wallpaper: str | Path,
        mode: Optional[str] = None,
        extract_mode: Optional[str] = None,
        surface_tint: Optional[float] = None,
        saturation: Optional[float] = None,
        accent_override: Optional[str] = None,
        hue_shift: Optional[float] = None,
    ) -> Palette:
        """Extract a Palette using explicit overrides or config defaults."""
        resolved_hue_shift = (
            float(getattr(self.config, "hue_shift", 0.0)) if hue_shift is None else float(hue_shift)
        )
        kwargs: Dict[str, object] = {
            "image_path": wallpaper,
            "mode": mode or self.config.mode,
            "extract_mode": extract_mode or self.config.extract_mode,
            "surface_tint": self.config.surface_tint if surface_tint is None else surface_tint,
            "saturation": self.config.saturation if saturation is None else saturation,
            "accent_override": accent_override,
        }
        if "hue_shift" in inspect.signature(extract_palette).parameters:
            kwargs["hue_shift"] = resolved_hue_shift
        return extract_palette(**kwargs)  # type: ignore[arg-type]

    def _capture_backup_if_needed(self) -> None:
        if load_backup(self.paths) is not None:
            return
        gsettings_snapshot: Dict[str, str] = {}
        for schema, key in _GSETTINGS_KEYS_TO_BACKUP:
            val = self.gsettings.get(schema, key)
            if val is not None and not val.strip().strip("'\"").lower().startswith("pigmint"):
                gsettings_snapshot[f"{schema}::{key}"] = val

        gt_snapshot: Dict[str, object] = {}
        if self.gsettings.has_schema("org.gnome.Terminal.ProfilesList"):
            gt_list = self.gsettings.dconf_read("/org/gnome/terminal/legacy/profiles:/list")
            if gt_list is None:
                raw_list = self.gsettings.get("org.gnome.Terminal.ProfilesList", "list")
                if raw_list and raw_list != "@as []":
                    gt_list = raw_list
            gt_default = self.gsettings.dconf_read("/org/gnome/terminal/legacy/profiles:/default")
            if gt_default is None:
                raw_default = self.gsettings.get("org.gnome.Terminal.ProfilesList", "default")
                if raw_default:
                    gt_default = raw_default if raw_default.startswith("'") else f"'{raw_default}'"
            gt_snapshot["list"] = gt_list
            gt_snapshot["default"] = gt_default
            target_uuid = resolve_gnome_terminal_target_uuid(self.gsettings)
            if target_uuid:
                base = f"/org/gnome/terminal/legacy/profiles:/:{target_uuid}/"
                gt_snapshot["uuid"] = target_uuid
                gt_snapshot["keys"] = {k: self.gsettings.dconf_read(f"{base}{k}") for k in _GNOME_TERM_DCONF_KEYS}

        save_backup(
            self.paths,
            {
                "captured_at": datetime.now(timezone.utc).isoformat(),
                "gsettings": gsettings_snapshot,
                "gnome_terminal": gt_snapshot,
                "vscode": snapshot_vscode_themes(self.paths),
                "t3code": snapshot_t3code(self.paths),
                "antigravity": snapshot_antigravity(self.paths),
                "gtk_settings": snapshot_gtk_settings(self.paths),
                "chromium": snapshot_chromium_preferences(self.paths),
                "apps": snapshot_apps(self.paths),
            },
        )

    def _apply_palette_locked(
        self,
        palette: Palette,
        accent_override: Optional[str] = None,
        set_wallpaper: bool = True,
        only_targets: Optional[Sequence[str]] = None,
        skip_targets: Optional[Sequence[str]] = None,
        dry_run: bool = False,
        record_history: bool = True,
        skip_if_state_matches_sig: Optional[Tuple[str, int]] = None,
        icon_base: Optional[str] = None,
    ) -> ApplyReport:
        state = load_state(self.paths)
        if skip_if_state_matches_sig is not None:
            sig = skip_if_state_matches_sig
            if _matches_recorded_signature(
                sig, state.get("wallpaper"), state.get("wallpaper_mtime_ns")
            ) or _matches_recorded_signature(
                sig, state.get("reset_wallpaper"), state.get("reset_wallpaper_mtime_ns")
            ):
                return ApplyReport(
                    palette=palette,
                    theme_name=str(state.get("active_theme_name") or ""),
                    icon_theme_name=str(state.get("active_icon_theme_name") or ""),
                    results=[],
                    dry_run=dry_run,
                    skipped=True,
                )

        gen = next_generation(state)
        slot = str(gen)
        icon_slot = str(gen)

        effective_config = (
            replace(self.config, icon_base=icon_base).validate()
            if icon_base is not None
            else self.config
        )
        sync_gs = _SynchronizedSettingsBackend(self.gsettings)
        ctx = TargetContext(
            palette=palette,
            paths=self.paths,
            config=effective_config,
            gsettings=sync_gs,
            slot=slot,
            icon_slot=icon_slot,
            set_wallpaper=set_wallpaper,
            dry_run=dry_run,
            system_themes_dir=self.system_themes_dir,
            system_icons_dir=self.system_icons_dir,
        )

        only_set = set(only_targets) if only_targets is not None else None
        skip_set = set(skip_targets) if skip_targets else set()
        enabled_targets: List[str] = []
        for tname in TARGET_ORDER:
            if only_set is not None and tname not in only_set:
                continue
            if tname in skip_set:
                continue
            if only_set is None and not self.config.targets.get(tname, True):
                continue
            enabled_targets.append(tname)
        if not enabled_targets:
            return ApplyReport(
                palette=palette,
                theme_name=ctx.theme_name,
                icon_theme_name=ctx.icon_theme_name,
                results=[
                    TargetResult(
                        name="targets",
                        status="failed",
                        message="No targets enabled; enable a target or adjust --only/--skip",
                    )
                ],
                dry_run=dry_run,
            )

        if not dry_run:
            self.paths.ensure_dirs()
            self._capture_backup_if_needed()
            atomic_write_text(
                self.paths.current_dir / "colors.toml",
                render_named_template("colors.toml.tpl", palette, self.paths.user_templates_dir),
            )
            palette_data = json.loads(palette.to_json())
            palette_data["accent_override"] = accent_override
            atomic_write_text(
                self.paths.current_dir / "palette.json",
                json.dumps(palette_data, indent=2) + "\n",
            )

        # Run targets concurrently (with gsettings serialized cleanly inside _SynchronizedSettingsBackend)
        results_map: Dict[str, TargetResult] = {}
        with ThreadPoolExecutor(max_workers=4) as pool:
            futures = {t: pool.submit(_TARGET_FUNCS[t], ctx) for t in enabled_targets}
            for tname, fut in futures.items():
                try:
                    results_map[tname] = fut.result()
                except Exception as exc:
                    results_map[tname] = TargetResult(name=tname, status="failed", message=str(exc))

        # Run user hooks strictly AFTER all parallel targets finish writing theme files
        if not dry_run and "apps" in results_map and results_map["apps"].status != "failed":
            hooks_ran = run_user_hooks(ctx)
            if hooks_ran > 0:
                results_map["apps"].message += f", ran {hooks_ran} hook(s)"

        ordered_results = [results_map[t] for t in enabled_targets]
        all_ok = all(r.status != "failed" for r in ordered_results)
        is_partial_apply = only_targets is not None or bool(skip_targets)
        updates_desktop_state = (not is_partial_apply) or (
            "wallpaper" in enabled_targets or "cinnamon_gtk" in enabled_targets
        )

        if not dry_run:
            now = datetime.now(timezone.utc).isoformat()
            next_state = dict(state)
            next_state["generation"] = gen
            if updates_desktop_state:
                next_state["last_apply_ok"] = all_ok
                next_state["last_attempt_at"] = now
                next_state["last_attempt_wallpaper"] = palette.wallpaper
                next_state["failed_targets"] = [
                    result.name for result in ordered_results if result.status == "failed"
                ]
            if "cinnamon_gtk" in results_map and results_map["cinnamon_gtk"].status == "applied":
                next_state["active_slot"] = slot
                next_state["active_theme_name"] = ctx.theme_name
            if "icons" in results_map and results_map["icons"].status == "applied":
                next_state["active_icon_slot"] = icon_slot
                next_state["active_icon_theme_name"] = ctx.icon_theme_name
            if all_ok and updates_desktop_state:
                next_state.update(
                    {
                        "wallpaper": palette.wallpaper,
                        "wallpaper_mtime_ns": _wallpaper_mtime_ns(palette.wallpaper) if palette.wallpaper else None,
                        "reset_wallpaper": None,
                        "reset_wallpaper_mtime_ns": None,
                        "mode": palette.mode,
                        "extract_mode": palette.extract_mode,
                        "surface_tint": palette.surface_tint,
                        "saturation": palette.saturation,
                        "hue_shift": float(getattr(palette, "hue_shift", 0.0)),
                        "accent": palette.accent,
                        "accent_override": accent_override,
                        "icon_base": effective_config.icon_base,
                        "applied_at": now,
                    }
                )
            save_state(self.paths, next_state)
            if record_history and all_ok and updates_desktop_state:
                push_history(
                    self.paths,
                    {
                        "wallpaper": palette.wallpaper,
                        "mode": palette.mode,
                        "extract_mode": palette.extract_mode,
                        "surface_tint": palette.surface_tint,
                        "saturation": palette.saturation,
                        "hue_shift": float(getattr(palette, "hue_shift", 0.0)),
                        "accent": palette.accent,
                        "accent_override": accent_override,
                        "icon_base": effective_config.icon_base,
                        "applied_at": now,
                    },
                )

        return ApplyReport(
            palette=palette,
            theme_name=ctx.theme_name,
            icon_theme_name=ctx.icon_theme_name,
            results=ordered_results,
            dry_run=dry_run,
        )

    def apply_palette(
        self,
        palette: Palette,
        accent_override: Optional[str] = None,
        set_wallpaper: bool = True,
        only_targets: Optional[Sequence[str]] = None,
        skip_targets: Optional[Sequence[str]] = None,
        dry_run: bool = False,
        record_history: bool = True,
    ) -> ApplyReport:
        """Apply an already-constructed Palette across all selected Linux Mint targets."""
        with acquire_lock(self.paths):
            return self._apply_palette_locked(
                palette=palette,
                accent_override=accent_override,
                set_wallpaper=set_wallpaper,
                only_targets=only_targets,
                skip_targets=skip_targets,
                dry_run=dry_run,
                record_history=record_history,
            )

    def apply(
        self,
        wallpaper: str | Path,
        mode: Optional[str] = None,
        extract_mode: Optional[str] = None,
        surface_tint: Optional[float] = None,
        saturation: Optional[float] = None,
        accent_override: Optional[str] = None,
        hue_shift: Optional[float] = None,
        set_wallpaper: bool = True,
        only_targets: Optional[Sequence[str]] = None,
        skip_targets: Optional[Sequence[str]] = None,
        dry_run: bool = False,
        record_history: bool = True,
        skip_if_state_matches_sig: Optional[Tuple[str, int]] = None,
        icon_base: Optional[str] = None,
    ) -> ApplyReport:
        """Extract palette from wallpaper and apply across all selected Linux Mint targets."""
        with acquire_lock(self.paths):
            palette = self.extract(
                wallpaper=wallpaper,
                mode=mode,
                extract_mode=extract_mode,
                surface_tint=surface_tint,
                saturation=saturation,
                accent_override=accent_override,
                hue_shift=hue_shift,
            )
            return self._apply_palette_locked(
                palette=palette,
                accent_override=accent_override,
                set_wallpaper=set_wallpaper,
                only_targets=only_targets,
                skip_targets=skip_targets,
                dry_run=dry_run,
                record_history=record_history,
                skip_if_state_matches_sig=skip_if_state_matches_sig,
                icon_base=icon_base,
            )

    def reset(self) -> Dict[str, object]:
        """Restore pre-Pigmint Mint defaults and cleanly remove Pigmint markers."""
        with acquire_lock(self.paths):
            backup = load_backup(self.paths)
            restored_keys: List[str] = []
            restore_failures: List[str] = []

            # Record the wallpaper we are about to restore BEFORE mutating gsettings so any
            # running `pigmint watch` daemon suppresses the resulting picture-uri event.
            state = load_state(self.paths)
            reset_wp_path: Optional[str] = None
            if backup and isinstance(backup.get("gsettings"), dict):
                raw_uri = backup["gsettings"].get("org.cinnamon.desktop.background::picture-uri")
                reset_wp_path = _uri_to_local_path(str(raw_uri) if raw_uri is not None else None)
            if reset_wp_path is None:
                cur_uri = self.gsettings.get("org.cinnamon.desktop.background", "picture-uri")
                reset_wp_path = _uri_to_local_path(cur_uri)
            state["reset_wallpaper"] = reset_wp_path
            state["reset_wallpaper_mtime_ns"] = _wallpaper_mtime_ns(reset_wp_path) if reset_wp_path else None
            save_state(self.paths, state)

            if backup and isinstance(backup.get("gsettings"), dict):
                for compound, val in backup["gsettings"].items():
                    schema, key = compound.split("::", 1)
                    if not self.gsettings.has_schema(schema):
                        continue
                    if self.gsettings.set(schema, key, str(val)):
                        restored_keys.append(compound)
                    else:
                        restore_failures.append(compound)

                gt = backup.get("gnome_terminal")
                if isinstance(gt, dict) and self.gsettings.has_schema("org.gnome.Terminal.ProfilesList"):
                    def _dconf_write(path: str, value: str) -> None:
                        if not self.gsettings.dconf_write(path, value):
                            restore_failures.append(path)

                    def _dconf_reset(path: str) -> None:
                        if not self.gsettings.dconf_reset(path):
                            restore_failures.append(path)

                    if gt.get("list") is None:
                        _dconf_reset("/org/gnome/terminal/legacy/profiles:/list")
                    else:
                        _dconf_write("/org/gnome/terminal/legacy/profiles:/list", str(gt["list"]))
                    if gt.get("default") is None:
                        _dconf_reset("/org/gnome/terminal/legacy/profiles:/default")
                    else:
                        _dconf_write("/org/gnome/terminal/legacy/profiles:/default", str(gt["default"]))
                    uuid = gt.get("uuid")
                    keys_map = gt.get("keys")
                    if isinstance(uuid, str) and isinstance(keys_map, dict):
                        base = f"/org/gnome/terminal/legacy/profiles:/:{uuid}/"
                        for k, v in keys_map.items():
                            if v is None:
                                _dconf_reset(f"{base}{k}")
                            else:
                                _dconf_write(f"{base}{k}", str(v))
            else:
                # Without a backup, ONLY revert keys currently pointing at Pigmint themes so we
                # never overwrite a user's Mint-L, Mint-Y-Aqua, or Light theme configuration.
                for schema, key, fallback_val, prefix in (
                    ("org.cinnamon.theme", "name", "Mint-Y-Dark", "Pigmint"),
                    ("org.cinnamon.desktop.interface", "gtk-theme", "Mint-Y-Dark", "Pigmint"),
                    ("org.cinnamon.desktop.interface", "icon-theme", "Mint-Y", "Pigmint-Icons"),
                    ("org.cinnamon.desktop.wm.preferences", "theme", "Mint-Y-Dark", "Pigmint"),
                    ("org.gnome.desktop.interface", "gtk-theme", "Mint-Y-Dark", "Pigmint"),
                    ("org.gnome.desktop.interface", "icon-theme", "Mint-Y", "Pigmint-Icons"),
                    ("org.x.editor.preferences.editor", "scheme", "classic", "pigmint"),
                ):
                    current = self.gsettings.get(schema, key)
                    if current is not None and current.startswith(prefix):
                        if self.gsettings.set(schema, key, fallback_val):
                            restored_keys.append(f"{schema}::{key}")
                        else:
                            restore_failures.append(f"{schema}::{key}")
                if state.get("active_theme_name"):
                    for schema, key in (
                        ("org.x.apps.portal", "color-scheme"),
                        ("org.gnome.desktop.interface", "color-scheme"),
                    ):
                        if not self.gsettings.has_schema(schema):
                            continue
                        if self.gsettings.set(schema, key, "default"):
                            restored_keys.append(f"{schema}::{key}")
                        else:
                            restore_failures.append(f"{schema}::{key}")

            # Clean GTK user overrides, browsers, terminals, editors, and apps
            xdg_config = self.paths.config_dir.parent
            cleaned_files: List[str] = []
            for gtk_css in (xdg_config / "gtk-3.0" / "gtk.css", xdg_config / "gtk-4.0" / "gtk.css"):
                if remove_marked_block(gtk_css):
                    cleaned_files.append(str(gtk_css))
            cleaned_files.extend(
                cleanup_gtk_settings(
                    self.paths,
                    backup.get("gtk_settings") if isinstance(backup, dict) else None,
                )
            )
            cleaned_files.extend(
                cleanup_t3code(
                    self.paths,
                    backup.get("t3code") if isinstance(backup, dict) else None,
                )
            )
            cleaned_files.extend(
                cleanup_antigravity(
                    self.paths,
                    backup.get("antigravity") if isinstance(backup, dict) else None,
                )
            )
            cleaned_files.extend(cleanup_firefox(self.paths.home))
            cleaned_files.extend(cleanup_terminals(xdg_config, self.paths.home))
            cleaned_files.extend(
                cleanup_chromium(
                    self.paths,
                    backup.get("chromium") if isinstance(backup, dict) else None,
                    locked_out=restore_failures,
                )
            )
            cleaned_files.extend(
                cleanup_vscode(
                    self.paths,
                    backup.get("vscode") if isinstance(backup, dict) else None,
                )
            )
            cleaned_files.extend(cleanup_xed(self.paths.home))
            cleaned_files.extend(
                cleanup_apps(
                    self.paths,
                    backup.get("apps") if isinstance(backup, dict) else None,
                )
            )

            # Only remove active Pigmint theme directories and backup.json when gsettings restore succeeded
            if not restore_failures:
                for link in (self.paths.themes_dir / "Pigmint", self.paths.icons_dir / "Pigmint-Icons"):
                    if link.is_symlink():
                        link.unlink()
                for base_dir, pattern in (
                    (self.paths.themes_dir, _THEME_GEN_RE),
                    (self.paths.icons_dir, _ICON_GEN_RE),
                ):
                    if base_dir.is_dir():
                        for entry in base_dir.iterdir():
                            if entry.is_dir() and not entry.is_symlink() and pattern.match(entry.name):
                                shutil.rmtree(entry, ignore_errors=True)
                if self.paths.current_dir.is_dir() and not self.paths.current_dir.is_symlink():
                    for item in self.paths.current_dir.iterdir():
                        try:
                            if item.is_dir() and not item.is_symlink():
                                shutil.rmtree(item)
                            else:
                                item.unlink()
                            cleaned_files.append(str(item))
                        except OSError:
                            pass
                clear_backup(self.paths)
                state.update(
                    {
                        "active_theme_name": None,
                        "active_icon_theme_name": None,
                        "wallpaper": None,
                        "wallpaper_mtime_ns": None,
                        "mode": None,
                        "extract_mode": None,
                        "surface_tint": None,
                        "saturation": None,
                        "hue_shift": None,
                        "accent": None,
                        "accent_override": None,
                        "icon_base": None,
                        "applied_at": None,
                        "last_apply_ok": None,
                        "last_attempt_at": None,
                        "last_attempt_wallpaper": None,
                        "failed_targets": [],
                    }
                )
                save_state(self.paths, state)

        return {
            "restored_keys": restored_keys,
            "restore_failures": restore_failures,
            "cleaned_files": cleaned_files,
        }

    def undo(self) -> Optional[ApplyReport]:
        """Revert history and state atomically so concurrent applies cannot be discarded."""
        with acquire_lock(self.paths):
            history = load_history(self.paths)
            if len(history) < 2:
                return None
            prev = history[1]
            wp = prev.get("wallpaper")
            if not wp or not Path(str(wp)).is_file():
                return None
            accent_override = prev.get("accent_override")
            icon_base = prev.get("icon_base")
            palette = self.extract(
                wallpaper=str(wp),
                mode=str(prev.get("mode", "auto")),
                extract_mode=str(prev.get("extract_mode", "auto")),
                surface_tint=float(prev.get("surface_tint", 0.45)),
                saturation=float(prev.get("saturation", 1.0)),
                hue_shift=float(prev.get("hue_shift", 0.0)),
                accent_override=accent_override if isinstance(accent_override, str) else None,
            )
            report = self._apply_palette_locked(
                palette=palette,
                accent_override=accent_override if isinstance(accent_override, str) else None,
                icon_base=icon_base if isinstance(icon_base, str) else None,
                record_history=False,
            )
            if report.ok:
                pop_previous_history(self.paths)
            return report

    def save_theme(self, name: str) -> Path:
        """Save the active generated palette & rendered files under ~/.config/pigmint/themes/<name>/."""
        clean = "".join(c for c in name if c.isalnum() or c in "-_ ").strip()
        if not clean or clean != name or "/" in name or "\\" in name or ".." in name:
            raise ValueError(
                f"Invalid theme name: {name!r}; use letters, numbers, spaces, '-' or '_'"
            )
        dest = self.paths.saved_themes_dir / clean
        with acquire_lock(self.paths):
            state = load_state(self.paths)
            if state.get("last_apply_ok") is False:
                raise RuntimeError(
                    "The last apply did not complete successfully; re-apply a theme before saving it"
                )
            if not state.get("applied_at") or not (self.paths.current_dir / "colors.toml").is_file():
                raise RuntimeError("No active Pigmint theme to save. Run `pigmint apply <wallpaper>` first.")
            dest.mkdir(parents=True, exist_ok=True)
            for item in self.paths.current_dir.iterdir():
                target = dest / item.name
                if item.is_dir() and not item.is_symlink():
                    if target.exists() or target.is_symlink():
                        if target.is_dir() and not target.is_symlink():
                            shutil.rmtree(target)
                        else:
                            target.unlink()
                    shutil.copytree(item, target, symlinks=True)
                elif item.is_file() or item.is_symlink():
                    shutil.copy2(item, target, follow_symlinks=False)
            pal_dest = dest / "palette.json"
            if pal_dest.is_file():
                try:
                    pal_data = json.loads(pal_dest.read_text(encoding="utf-8"))
                except (json.JSONDecodeError, OSError):
                    pal_data = None
                if isinstance(pal_data, dict):
                    changed = False
                    for key in ("accent_override", "hue_shift", "icon_base"):
                        if key in state:
                            pal_data[key] = state[key]
                            changed = True
                    if changed:
                        atomic_write_text(pal_dest, json.dumps(pal_data, indent=2) + "\n")
        return dest

    def load_theme(self, name: str) -> ApplyReport:
        """Re-apply a previously saved theme by reading its stored wallpaper & settings."""
        if not name or "/" in name or "\\" in name or ".." in name:
            raise ValueError(f"Invalid saved theme name: {name!r}")
        theme_dir = self.paths.saved_themes_dir / name
        if theme_dir.resolve().parent != self.paths.saved_themes_dir.resolve():
            raise ValueError(f"Invalid saved theme path: {name!r}")
        pal_file = theme_dir / "palette.json"
        toml_file = theme_dir / "colors.toml"
        if not toml_file.is_file():
            raise FileNotFoundError(f"Saved theme not found: {name}")
        from pigmint.palette import Palette as _Pal

        pal = _Pal.from_colors_toml(toml_file.read_text(encoding="utf-8"))
        meta: Dict[str, object] = {}
        if pal_file.is_file():
            try:
                loaded = json.loads(pal_file.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    meta = loaded
            except (json.JSONDecodeError, OSError):
                meta = {}

        def _safe_float(val: object, fallback: float) -> float:
            if val is None or isinstance(val, bool):
                return fallback
            try:
                return float(val)  # type: ignore[arg-type]
            except (TypeError, ValueError):
                return fallback

        wallpaper = meta.get("wallpaper") or pal.wallpaper
        surface_tint = _safe_float(meta.get("surface_tint"), pal.surface_tint)
        saturation = _safe_float(meta.get("saturation"), pal.saturation)
        if "accent_override" in meta:
            raw_override = meta.get("accent_override")
            accent_override = raw_override if isinstance(raw_override, str) and raw_override else None
        else:
            accent_override = pal.accent
        hue_shift = _safe_float(meta.get("hue_shift"), float(getattr(pal, "hue_shift", 0.0)))
        raw_icon_base = meta.get("icon_base")
        icon_base = raw_icon_base if isinstance(raw_icon_base, str) and raw_icon_base else None

        wp_str = str(wallpaper or "").strip()
        if wp_str and Path(wp_str).expanduser().is_file():
            return self.apply(
                wallpaper=wp_str,
                mode=pal.mode,
                extract_mode=pal.extract_mode,
                surface_tint=surface_tint,
                saturation=saturation,
                accent_override=accent_override,
                hue_shift=hue_shift,
                icon_base=icon_base,
                set_wallpaper=True,
            )
        # Saved wallpaper was moved/deleted: apply the saved colors.toml palette directly instead of crashing
        return self.apply_palette(
            palette=pal,
            accent_override=accent_override,
            set_wallpaper=False,
        )

    def delete_theme(self, name: str) -> bool:
        """Safely delete a saved theme directory under ~/.config/pigmint/themes/<name>/."""
        if not name or "/" in name or "\\" in name or ".." in name or name == ".":
            raise ValueError(f"Invalid saved theme name: {name!r}")
        theme_dir = self.paths.saved_themes_dir / name
        if theme_dir.resolve().parent != self.paths.saved_themes_dir.resolve():
            raise ValueError(f"Invalid saved theme path: {name!r}")
        if theme_dir.is_dir() and not theme_dir.is_symlink():
            shutil.rmtree(theme_dir)
            return True
        return False

    def import_omarchy(
        self,
        source: str | Path,
        set_wallpaper: bool = True,
        dry_run: bool = False,
    ) -> ApplyReport:
        """Import and apply an Omarchy theme directory or `colors.toml` file."""
        src = Path(source).expanduser()
        theme_dir: Optional[Path] = None
        if src.is_dir():
            theme_dir = src
            toml_path = src / "colors.toml"
        elif src.is_file():
            toml_path = src
            theme_dir = src.parent
        else:
            raise FileNotFoundError(f"Omarchy theme source not found: {src}")

        if not toml_path.is_file():
            raise FileNotFoundError(f"colors.toml not found in Omarchy theme: {src}")

        palette = Palette.from_colors_toml(toml_path.read_text(encoding="utf-8"))
        if palette.wallpaper and theme_dir is not None:
            wallpaper_path = Path(palette.wallpaper).expanduser()
            if not wallpaper_path.is_absolute():
                wallpaper_path = theme_dir / wallpaper_path
            if wallpaper_path.is_file():
                palette.wallpaper = str(wallpaper_path.resolve())
        has_valid_wp = bool(palette.wallpaper and Path(palette.wallpaper).expanduser().is_file())
        if not has_valid_wp and theme_dir is not None:
            bg_dir = theme_dir / "backgrounds"
            if bg_dir.is_dir():
                exts = {".png", ".jpg", ".jpeg", ".webp"}
                bg_images = sorted(
                    p for p in bg_dir.iterdir() if p.is_file() and p.suffix.lower() in exts
                )
                if bg_images:
                    palette.wallpaper = str(bg_images[0].resolve())
                    has_valid_wp = True

        return self.apply_palette(
            palette=palette,
            set_wallpaper=set_wallpaper and has_valid_wp,
            dry_run=dry_run,
        )

    def cycle_wallpaper(
        self,
        random_pick: bool = False,
        mode: Optional[str] = None,
        extract_mode: Optional[str] = None,
        surface_tint: Optional[float] = None,
        saturation: Optional[float] = None,
        hue_shift: Optional[float] = None,
        accent_override: Optional[str] = None,
        icon_base: Optional[str] = None,
        dry_run: bool = False,
    ) -> ApplyReport:
        """Discover local wallpapers and apply the next (or random) one."""
        exts = {".png", ".jpg", ".jpeg", ".webp"}
        search_dirs: List[Path] = [
            self.paths.home / "Pictures" / "Wallpapers",
            self.paths.home / "Pictures",
            _SYSTEM_BACKGROUNDS_DIR,
        ]
        for extra_dir in self.config.wallpaper_dirs:
            search_dirs.append(Path(extra_dir).expanduser())

        seen: set[Path] = set()
        candidates: List[Path] = []
        for extra_file in self.config.extra_wallpapers:
            item = Path(extra_file).expanduser()
            if not item.is_file() or item.suffix.lower() not in exts:
                continue
            try:
                resolved = item.resolve()
            except OSError:
                continue
            if resolved not in seen:
                seen.add(resolved)
                candidates.append(resolved)
        for root in search_dirs:
            try:
                if not root.is_dir():
                    continue
            except OSError:
                continue
            for dirpath, _dirnames, filenames in os.walk(root, onerror=lambda _exc: None):
                for fname in filenames:
                    item = Path(dirpath) / fname
                    if item.suffix.lower() not in exts:
                        continue
                    try:
                        if not item.is_file():
                            continue
                        resolved = item.resolve()
                    except OSError:
                        continue
                    if resolved not in seen:
                        seen.add(resolved)
                        candidates.append(resolved)
        candidates.sort(key=lambda p: str(p))
        if not candidates:
            locations = [str(path) for path in search_dirs]
            raise FileNotFoundError(
                "No wallpapers found. Add images to your configured wallpaper folders "
                f"or extra wallpaper list (searched: {', '.join(locations)})"
            )

        # Selection and application share one lock scope. Otherwise two concurrent
        # `next` calls can both read the same current wallpaper and choose the same next.
        with acquire_lock(self.paths):
            state = load_state(self.paths)
            raw_cur = state.get("wallpaper")
            cur_resolved: Optional[Path] = None
            if isinstance(raw_cur, str) and raw_cur:
                try:
                    cur_resolved = Path(raw_cur).expanduser().resolve()
                except OSError:
                    cur_resolved = None

            if random_pick:
                pool = [p for p in candidates if p != cur_resolved] if len(candidates) >= 2 else candidates
                chosen = random.choice(pool)
            else:
                if cur_resolved is not None and cur_resolved in candidates:
                    idx = candidates.index(cur_resolved)
                    chosen = candidates[(idx + 1) % len(candidates)]
                else:
                    chosen = candidates[0]

            palette = self.extract(
                wallpaper=chosen,
                mode=mode,
                extract_mode=extract_mode,
                surface_tint=surface_tint,
                saturation=saturation,
                hue_shift=hue_shift,
                accent_override=accent_override,
            )
            return self._apply_palette_locked(
                palette=palette,
                accent_override=accent_override,
                icon_base=icon_base,
                dry_run=dry_run,
            )

    def list_saved_themes(self) -> List[str]:
        if not self.paths.saved_themes_dir.is_dir():
            return []
        return sorted(d.name for d in self.paths.saved_themes_dir.iterdir() if d.is_dir() and (d / "colors.toml").is_file())

    def get_history(self) -> List[Dict[str, object]]:
        return load_history(self.paths)
