"""Shared target result types, context, atomic file helpers, and marker-block helpers."""

from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Literal

from pigmint.config import PigmintConfig
from pigmint.gsettings import SettingsBackend
from pigmint.palette import Palette
from pigmint.state import PigmintPaths


@dataclass
class TargetResult:
    """Outcome reported by an individual system target."""

    name: str
    status: Literal["applied", "skipped", "failed"]
    message: str = ""
    files_written: List[str] = field(default_factory=list)


@dataclass
class TargetContext:
    """Execution context passed to all system targets."""

    palette: Palette
    paths: PigmintPaths
    config: PigmintConfig
    gsettings: SettingsBackend
    slot: str  # monotonic generation string e.g. "1", "2", ...
    icon_slot: str
    set_wallpaper: bool = True
    dry_run: bool = False
    system_themes_dir: Path = Path("/usr/share/themes")
    system_icons_dir: Path = Path("/usr/share/icons")

    @property
    def theme_name(self) -> str:
        return f"Pigmint-{self.slot}"

    @property
    def icon_theme_name(self) -> str:
        return f"Pigmint-Icons-{self.icon_slot}"


def atomic_write_text(file_path: Path, content: str, mode: int | None = None) -> None:
    """Atomically write UTF-8 text to file_path via a same-directory temporary file."""
    file_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{file_path.name}.", suffix=".pigmint-tmp", dir=str(file_path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        if mode is not None:
            os.chmod(tmp_path, mode)
        elif file_path.is_file():
            os.chmod(tmp_path, file_path.stat().st_mode & 0o777)
        tmp_path.replace(file_path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def upsert_marked_block(
    file_path: Path,
    block_body: str,
    start_marker: str = "/* >>> PIGMINT START >>> */",
    end_marker: str = "/* <<< PIGMINT END <<< */",
    prepend: bool = False,
) -> None:
    """Insert or replace a marker-delimited block in a text file atomically without clobbering user content."""
    file_path.parent.mkdir(parents=True, exist_ok=True)
    block = f"{start_marker}\n{block_body.rstrip()}\n{end_marker}\n"
    existing = file_path.read_text(encoding="utf-8") if file_path.is_file() else ""

    start_idx = existing.find(start_marker)
    end_idx = existing.find(end_marker)
    if start_idx != -1 and end_idx != -1 and end_idx > start_idx:
        end_line_end = existing.find("\n", end_idx)
        end_line_end = len(existing) if end_line_end == -1 else end_line_end + 1
        updated = existing[:start_idx] + block + existing[end_line_end:]
    elif prepend:
        updated = block + existing
    else:
        sep = "\n" if existing and not existing.endswith("\n") else ""
        updated = existing + sep + block

    atomic_write_text(file_path, updated)


def remove_marked_block(
    file_path: Path,
    start_marker: str = "/* >>> PIGMINT START >>> */",
    end_marker: str = "/* <<< PIGMINT END <<< */",
) -> bool:
    """Atomically remove a marker-delimited block while preserving surrounding user lines."""
    if not file_path.is_file():
        return False
    existing = file_path.read_text(encoding="utf-8")
    start_idx = existing.find(start_marker)
    end_idx = existing.find(end_marker)
    if start_idx == -1 or end_idx == -1 or end_idx < start_idx:
        return False
    end_line_end = existing.find("\n", end_idx)
    end_line_end = len(existing) if end_line_end == -1 else end_line_end + 1

    updated = existing[:start_idx] + existing[end_line_end:]
    if updated.strip() == "":
        file_path.unlink()
    else:
        atomic_write_text(file_path, updated)
    return True
