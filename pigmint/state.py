"""XDG paths, locking, dual-slot state, backup snapshot, history, and saved themes."""

from __future__ import annotations

import fcntl
import json
import os
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional


@dataclass
class PigmintPaths:
    """Resolved XDG paths for Pigmint (resolved dynamically for clean test isolation)."""

    home: Path
    config_dir: Path
    state_dir: Path
    data_dir: Path
    themes_dir: Path
    icons_dir: Path
    cache_dir: Optional[Path] = None

    def __post_init__(self) -> None:
        if self.cache_dir is None:
            self.cache_dir = self.home / ".cache" / "pigmint"

    @classmethod
    def from_env(cls, home_override: Optional[Path] = None) -> "PigmintPaths":
        home = (home_override or Path(os.environ.get("HOME", str(Path.home())))).expanduser().resolve()
        xdg_config = Path(os.environ.get("XDG_CONFIG_HOME") or (home / ".config"))
        xdg_state = Path(os.environ.get("XDG_STATE_HOME") or (home / ".local" / "state"))
        xdg_data = Path(os.environ.get("XDG_DATA_HOME") or (home / ".local" / "share"))
        xdg_cache = Path(os.environ.get("XDG_CACHE_HOME") or (home / ".cache"))
        return cls(
            home=home,
            config_dir=xdg_config / "pigmint",
            state_dir=xdg_state / "pigmint",
            data_dir=xdg_data / "pigmint",
            themes_dir=home / ".themes",
            icons_dir=home / ".icons",
            cache_dir=xdg_cache / "pigmint",
        )

    @property
    def config_file(self) -> Path:
        return self.config_dir / "config.toml"

    @property
    def user_templates_dir(self) -> Path:
        return self.config_dir / "templates"

    @property
    def hooks_dir(self) -> Path:
        return self.config_dir / "hooks.d"

    @property
    def saved_themes_dir(self) -> Path:
        return self.config_dir / "themes"

    @property
    def current_dir(self) -> Path:
        return self.state_dir / "current"

    @property
    def state_file(self) -> Path:
        return self.state_dir / "state.json"

    @property
    def backup_file(self) -> Path:
        return self.state_dir / "backup.json"

    @property
    def history_file(self) -> Path:
        return self.state_dir / "history.json"

    @property
    def lock_file(self) -> Path:
        return self.state_dir / "apply.lock"

    @property
    def watcher_lock_file(self) -> Path:
        return self.state_dir / "watcher.lock"

    def ensure_dirs(self) -> None:
        dirs = (
            self.config_dir,
            self.user_templates_dir,
            self.hooks_dir,
            self.saved_themes_dir,
            self.state_dir,
            self.current_dir,
            self.data_dir,
            self.cache_dir,
            self.themes_dir,
            self.icons_dir,
        )
        for d in dirs:
            if d is not None:
                d.mkdir(parents=True, exist_ok=True)


@contextmanager
def acquire_lock(paths: PigmintPaths) -> Iterator[None]:
    """Acquire an advisory flock around theme apply/reset operations."""
    paths.state_dir.mkdir(parents=True, exist_ok=True)
    with open(paths.lock_file, "w", encoding="utf-8") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def _read_json(path: Path, default: Any) -> Any:
    if not path.is_file():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeError, OSError):
        return default


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    content = json.dumps(data, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        tmp_path.replace(path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink()
        raise


def load_state(paths: PigmintPaths) -> Dict[str, Any]:
    """Load runtime state, recovering cleanly from malformed or incomplete JSON."""
    defaults: Dict[str, Any] = {
        "generation": 0,
        "active_slot": "B",
        "active_theme_name": None,
        "active_icon_theme_name": None,
        "wallpaper": None,
        "mode": None,
        "extract_mode": None,
        "accent": None,
        "applied_at": None,
        "last_apply_ok": None,
        "failed_targets": [],
    }
    data = _read_json(paths.state_file, {})
    if isinstance(data, dict):
        defaults.update(data)
    return defaults


def save_state(paths: PigmintPaths, state: Dict[str, Any]) -> None:
    _write_json(paths.state_file, state)


def next_slot(current_slot: Optional[str]) -> str:
    """Alternate A <-> B (legacy helper; monotonic generation is preferred)."""
    return "B" if current_slot == "A" else "A"


def next_generation(state: Dict[str, Any]) -> int:
    """Return a monotonically increasing integer generation so Muffin/GTK never serve stale cached themes."""
    try:
        current = int(state.get("generation") or 0)
    except (TypeError, ValueError):
        current = 0
    return current + 1


def load_backup(paths: PigmintPaths) -> Optional[Dict[str, Any]]:
    data = _read_json(paths.backup_file, None)
    return data if isinstance(data, dict) else None


def save_backup(paths: PigmintPaths, backup: Dict[str, Any]) -> None:
    _write_json(paths.backup_file, backup)


def clear_backup(paths: PigmintPaths) -> None:
    if paths.backup_file.exists():
        paths.backup_file.unlink()


def load_history(paths: PigmintPaths) -> List[Dict[str, Any]]:
    data = _read_json(paths.history_file, [])
    if not isinstance(data, list):
        return []
    return [entry for entry in data if isinstance(entry, dict)]


def push_history(paths: PigmintPaths, entry: Dict[str, Any], max_entries: int = 25) -> None:
    history = load_history(paths)
    history.insert(0, entry)
    _write_json(paths.history_file, history[:max_entries])


def save_history(paths: PigmintPaths, history: List[Dict[str, Any]]) -> None:
    _write_json(paths.history_file, history)


def pop_previous_history(paths: PigmintPaths) -> Optional[Dict[str, Any]]:
    """Pop the current top entry and return the previous entry to revert to."""
    history = load_history(paths)
    if len(history) < 2:
        return None
    history.pop(0)
    save_history(paths, history)
    return history[0]
