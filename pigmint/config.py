"""Configuration management for Pigmint (~/.config/pigmint/config.toml)."""

from __future__ import annotations

import json
import math
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10 (Linux Mint 21)
    import tomli as tomllib  # type: ignore[no-redef]

from pigmint.palette import EXTRACT_MODES

DEFAULT_TARGETS: Dict[str, bool] = {
    "wallpaper": True,
    "cinnamon_gtk": True,
    "icons": True,
    "xed": True,
    "terminals": True,
    "firefox": True,
    "chromium": True,
    "vscode": True,
    "t3code": True,
    "antigravity": True,
    "apps": True,
}


def _clamp_finite(value: object, default: float, low: float, high: float) -> float:
    try:
        numeric = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        return default
    if not math.isfinite(numeric):
        return default
    return max(low, min(high, numeric))


def _parse_bool(value: object, default: bool = False) -> bool:
    """Strictly parse a boolean, supporting real bools and 'true'/'false' strings."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered == "true":
            return True
        if lowered == "false":
            return False
    return default


def _clean_str_list(value: object) -> List[str]:
    """Normalize a list of strings: strip whitespace, drop empties, deduplicate preserving order."""
    if not isinstance(value, list):
        return []
    seen: set[str] = set()
    cleaned: List[str] = []
    for item in value:
        if not isinstance(item, str):
            continue
        s = item.strip()
        if s and s not in seen:
            seen.add(s)
            cleaned.append(s)
    return cleaned


@dataclass
class PigmintConfig:
    """User configuration persisted in ~/.config/pigmint/config.toml."""

    mode: str = "auto"  # "auto" | "dark" | "light"
    icon_base: str = "auto"  # "auto" | "Mint-Y" | "Mint-L" | "Mint-X" | installed theme
    extract_mode: str = "auto"
    surface_tint: float = 0.45
    saturation: float = 1.0
    hue_shift: float = 0.0
    watch_debounce_ms: int = 400
    osc_broadcast: bool = False
    wallpaper_dirs: List[str] = field(default_factory=list)
    extra_wallpapers: List[str] = field(default_factory=list)
    targets: Dict[str, bool] = field(default_factory=lambda: dict(DEFAULT_TARGETS))

    def validate(self) -> "PigmintConfig":
        if self.mode not in ("auto", "dark", "light"):
            self.mode = "auto"
        cleaned_icon_base = str(self.icon_base).strip() if self.icon_base is not None else ""
        self.icon_base = cleaned_icon_base or "auto"
        if self.extract_mode not in EXTRACT_MODES:
            self.extract_mode = "auto"
        self.surface_tint = _clamp_finite(self.surface_tint, 0.45, 0.0, 1.0)
        self.saturation = _clamp_finite(self.saturation, 1.0, 0.2, 1.8)
        self.hue_shift = _clamp_finite(self.hue_shift, 0.0, -180.0, 180.0)
        try:
            debounce = int(self.watch_debounce_ms)
        except (TypeError, ValueError, OverflowError):
            debounce = 400
        self.watch_debounce_ms = max(100, min(10000, debounce))
        self.osc_broadcast = _parse_bool(self.osc_broadcast, False)
        self.wallpaper_dirs = _clean_str_list(self.wallpaper_dirs)
        self.extra_wallpapers = _clean_str_list(self.extra_wallpapers)
        merged = dict(DEFAULT_TARGETS)
        merged.update(
            {k: _parse_bool(v, DEFAULT_TARGETS[k]) for k, v in self.targets.items() if k in DEFAULT_TARGETS}
        )
        self.targets = merged
        return self

    def to_toml(self) -> str:
        safe_icon_base = self.icon_base.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "").replace("\r", "")
        lines = [
            f'mode = "{self.mode}"',
            f'icon_base = "{safe_icon_base}"',
            f'extract_mode = "{self.extract_mode}"',
            f"surface_tint = {self.surface_tint:.2f}",
            f"saturation = {self.saturation:.2f}",
            f"hue_shift = {self.hue_shift:.2f}",
            f"watch_debounce_ms = {self.watch_debounce_ms}",
            f"osc_broadcast = {'true' if self.osc_broadcast else 'false'}",
            f"wallpaper_dirs = {json.dumps(self.wallpaper_dirs)}",
            f"extra_wallpapers = {json.dumps(self.extra_wallpapers)}",
            "",
            "[targets]",
        ]
        for key, enabled in self.targets.items():
            lines.append(f"{key} = {'true' if enabled else 'false'}")
        return "\n".join(lines) + "\n"

    def save(self, path: Path) -> None:
        self.validate()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.pigmint-tmp")
        tmp.write_text(self.to_toml(), encoding="utf-8")
        tmp.replace(path)

    @classmethod
    def load(cls, path: Path) -> "PigmintConfig":
        try:
            if not path.is_file():
                return cls().validate()
            raw = tomllib.loads(path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                raise ValueError("configuration root must be a TOML table")
            targets = dict(DEFAULT_TARGETS)
            if isinstance(raw.get("targets"), dict):
                for k, v in raw["targets"].items():
                    if k in targets:
                        targets[k] = _parse_bool(v, targets[k])
            raw_icon_base = raw.get("icon_base")
            if raw_icon_base is None and isinstance(raw.get("theme"), dict):
                raw_icon_base = raw["theme"].get("icon_base")
            icon_base = "auto" if raw_icon_base is None else str(raw_icon_base)
            return cls(
                mode=str(raw.get("mode", "auto")),
                icon_base=icon_base,
                extract_mode=str(raw.get("extract_mode", "auto")),
                surface_tint=raw.get("surface_tint", 0.45),  # type: ignore[arg-type]
                saturation=raw.get("saturation", 1.0),  # type: ignore[arg-type]
                hue_shift=raw.get("hue_shift", 0.0),  # type: ignore[arg-type]
                watch_debounce_ms=raw.get("watch_debounce_ms", 400),  # type: ignore[arg-type]
                osc_broadcast=_parse_bool(raw.get("osc_broadcast", False), False),
                wallpaper_dirs=_clean_str_list(raw.get("wallpaper_dirs")),
                extra_wallpapers=_clean_str_list(raw.get("extra_wallpapers")),
                targets=targets,
            ).validate()
        except (tomllib.TOMLDecodeError, OSError, ValueError, TypeError, OverflowError) as exc:
            print(f"Warning: ignoring invalid config {path}: {exc}", file=sys.stderr)
            return cls().validate()
