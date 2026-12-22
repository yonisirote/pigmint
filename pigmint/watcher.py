"""Background watcher for Cinnamon desktop wallpaper changes via `gsettings monitor`."""

from __future__ import annotations

import fcntl
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Optional, Tuple
from urllib.parse import unquote, urlparse

from pigmint.config import PigmintConfig
from pigmint.engine import PigmintEngine
from pigmint.state import PigmintPaths, load_state

_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif", ".tif", ".tiff"}


def parse_picture_uri(raw: str) -> Optional[Path]:
    """Extract a local filesystem Path from a `gsettings` / `gsettings monitor` picture-uri value."""
    text = raw.strip()
    if not text:
        return None
    if text.startswith("picture-uri:"):
        text = text.split(":", 1)[1].strip()
    if (text.startswith("'") and text.endswith("'")) or (text.startswith('"') and text.endswith('"')):
        text = text[1:-1]
    text = text.strip()
    if not text:
        return None

    if text.startswith("file://"):
        parsed = urlparse(text)
        decoded = unquote(parsed.path)
        return Path(decoded)
    if text.startswith("/"):
        return Path(text)
    return None


def _file_signature(path: Path) -> Optional[Tuple[str, int]]:
    try:
        resolved = path.expanduser().resolve()
        st = resolved.stat()
        if not resolved.is_file():
            return None
        return (str(resolved), st.st_mtime_ns)
    except OSError:
        return None


def _matches_recorded(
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


def is_watcher_running(paths: PigmintPaths) -> bool:
    """Return True if another Pigmint watcher currently holds the singleton watcher lock."""
    lock_file = paths.watcher_lock_file
    if not lock_file.exists():
        return False
    try:
        with open(lock_file, "a+", encoding="utf-8") as fh:
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
            else:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                return False
    except OSError:
        return False


class WallpaperWatcher:
    """Watches Cinnamon `picture-uri` changes, debounces bursts, and triggers Pigmint."""

    def __init__(self, engine: PigmintEngine, debounce_ms: int = 400) -> None:
        self.engine = engine
        self.debounce_sec = max(0.05, debounce_ms / 1000.0)
        self._last_sig: Optional[Tuple[str, int]] = None
        state = load_state(self.engine.paths)
        if state.get("wallpaper"):
            self._last_sig = _file_signature(Path(str(state["wallpaper"])))

    def handle_uri_event(self, raw_uri: str) -> bool:
        """Process a single URI update. Returns True if Pigmint applied a new wallpaper."""
        path = parse_picture_uri(raw_uri)
        if path is None:
            return False
        if path.suffix.lower() not in _IMAGE_EXTS:
            # Ignore Cinnamon XML slideshow manifests or non-image URIs cleanly
            return False
        sig = _file_signature(path)
        if sig is None:
            return False
        if sig == self._last_sig:
            return False

        # Re-read persisted state so manual CLI/GUI applies (with custom mode/accent)
        # and `pigmint reset` are never overwritten by the resulting picture-uri event.
        state = load_state(self.engine.paths)
        if _matches_recorded(sig, state.get("wallpaper"), state.get("wallpaper_mtime_ns")):
            self._last_sig = sig
            return False
        if _matches_recorded(sig, state.get("reset_wallpaper"), state.get("reset_wallpaper_mtime_ns")):
            self._last_sig = sig
            return False

        # Reload config so user edits to config.toml take effect without restarting watcher
        self.engine.config = PigmintConfig.load(self.engine.paths.config_file)

        # Also pass the signature into apply() so the state check is atomic under the apply lock
        # and cannot race with a concurrent manual apply/reset.
        report = self.engine.apply(
            path,
            set_wallpaper=False,
            skip_if_state_matches_sig=sig,
        )
        if report.skipped:
            self._last_sig = sig
            return False
        if report.ok:
            self._last_sig = sig
            return True
        return False

    def run(self) -> int:
        """Monitor `org.cinnamon.desktop.background picture-uri` until interrupted."""
        schema = "org.cinnamon.desktop.background"
        if not self.engine.gsettings.has_schema(schema):
            print(f"Error: GSettings schema '{schema}' not found.", file=sys.stderr)
            return 1

        self.engine.paths.state_dir.mkdir(parents=True, exist_ok=True)
        lock_fh = open(self.engine.paths.watcher_lock_file, "a+", encoding="utf-8")
        try:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            lock_fh.close()
            print("[pigmint-watch] Another watcher instance is already running; exiting.", file=sys.stderr)
            return 2

        proc = subprocess.Popen(
            ["gsettings", "monitor", schema, "picture-uri"],
            stdout=subprocess.PIPE,
            stderr=None,
            text=True,
            bufsize=1,
        )

        cond = threading.Condition()
        stop_requested = False
        pending_line: Optional[str] = None
        due_time: float = 0.0

        def _worker() -> None:
            nonlocal pending_line
            while True:
                with cond:
                    while True:
                        if stop_requested:
                            return
                        if pending_line is None:
                            cond.wait()
                            continue
                        remaining = due_time - time.monotonic()
                        if remaining <= 0:
                            raw = pending_line
                            pending_line = None
                            break
                        cond.wait(timeout=remaining)
                try:
                    applied = self.handle_uri_event(raw)
                    if applied:
                        print(f"[pigmint-watch] Applied theme for {parse_picture_uri(raw)}", flush=True)
                except Exception as exc:
                    print(f"[pigmint-watch] Error applying wallpaper: {exc}", file=sys.stderr, flush=True)

        worker = threading.Thread(target=_worker, name="pigmint-watch-worker", daemon=False)
        worker.start()

        def _on_signal(_signum: int, _frame: object) -> None:
            nonlocal stop_requested
            with cond:
                stop_requested = True
                cond.notify_all()
            if proc.poll() is None:
                proc.terminate()

        signal.signal(signal.SIGINT, _on_signal)
        signal.signal(signal.SIGTERM, _on_signal)

        print("[pigmint-watch] Listening for Cinnamon wallpaper changes...", flush=True)
        unexpected_exit = False
        try:
            assert proc.stdout is not None
            for line in proc.stdout:
                with cond:
                    if stop_requested:
                        break
                    if line.strip():
                        pending_line = line
                        due_time = time.monotonic() + self.debounce_sec
                        cond.notify_all()
            with cond:
                if not stop_requested:
                    unexpected_exit = True
                    stop_requested = True
                    cond.notify_all()
        finally:
            with cond:
                if not stop_requested:
                    stop_requested = True
                cond.notify_all()
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
            worker.join(timeout=15)
            try:
                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
            finally:
                lock_fh.close()
        if unexpected_exit:
            code = proc.poll()
            print(
                f"[pigmint-watch] gsettings monitor exited unexpectedly (returncode={code}); exiting for restart.",
                file=sys.stderr,
                flush=True,
            )
            return 1
        return 0
