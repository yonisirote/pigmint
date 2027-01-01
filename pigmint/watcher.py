"""Background watcher for Cinnamon desktop wallpaper changes via `gsettings monitor`."""

from __future__ import annotations

import fcntl
import os
import shutil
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


def start_watcher_background(paths: PigmintPaths) -> bool:
    """Spawn `python -m pigmint watch` in the background if not already running."""
    if is_watcher_running(paths):
        return True
    try:
        proc = subprocess.Popen(
            [sys.executable, "-m", "pigmint", "watch"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError:
        return False
    deadline = time.monotonic() + 0.8
    while time.monotonic() < deadline:
        if is_watcher_running(paths):
            return True
        rc = proc.poll()
        if rc is not None:
            return rc == 0
        time.sleep(0.05)
    return is_watcher_running(paths) or proc.poll() is None


def _is_verified_pigmint_pid(pid: int) -> bool:
    """Return True if pid belongs to the current user and its /proc cmdline runs pigmint."""
    if pid <= 0 or pid == os.getpid():
        return False
    proc_dir = Path("/proc") / str(pid)
    if not Path("/proc").is_dir():
        return True
    try:
        if proc_dir.stat().st_uid != os.getuid():
            return False
        cmdline = (proc_dir / "cmdline").read_bytes().decode("utf-8", errors="ignore")
    except OSError:
        return False
    return "pigmint" in cmdline.lower()


def _find_lock_holder_pids(paths: PigmintPaths) -> list[int]:
    """Find current-user pigmint PIDs holding an open fd to paths.watcher_lock_file.

    Handles legacy watcher processes started before PID recording was added (empty lock file).
    """
    proc_root = Path("/proc")
    if not proc_root.is_dir() or not paths.watcher_lock_file.exists():
        return []
    try:
        lock_target = str(paths.watcher_lock_file.resolve())
    except OSError:
        lock_target = str(paths.watcher_lock_file)

    my_uid = os.getuid()
    my_pid = os.getpid()
    holders: list[int] = []
    try:
        entries = list(proc_root.iterdir())
    except OSError:
        return []

    for entry in entries:
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        if pid == my_pid:
            continue
        try:
            if entry.stat().st_uid != my_uid:
                continue
            cmdline = (entry / "cmdline").read_bytes().decode("utf-8", errors="ignore")
        except OSError:
            continue
        if "pigmint" not in cmdline.lower():
            continue
        fd_dir = entry / "fd"
        try:
            fds = list(fd_dir.iterdir())
        except OSError:
            continue
        for fd_entry in fds:
            try:
                target = os.readlink(fd_entry)
            except OSError:
                continue
            if target == lock_target or target == f"{lock_target} (deleted)":
                holders.append(pid)
                break
    return holders


def stop_watcher(paths: PigmintPaths) -> bool:
    """Stop a running Pigmint watcher (systemd, recorded PID, and /proc fd-holder fallback)."""
    if not is_watcher_running(paths):
        return False

    systemctl = shutil.which("systemctl")
    if systemctl and os.environ.get("PIGMINT_SKIP_SYSTEMCTL") != "1":
        try:
            check = subprocess.run(
                [systemctl, "--user", "is-active", "--quiet", "pigmint-watcher.service"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=2,
                check=False,
            )
            if check.returncode == 0:
                subprocess.run(
                    [systemctl, "--user", "stop", "pigmint-watcher.service"],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=3,
                    check=False,
                )
        except (OSError, subprocess.SubprocessError):
            pass

    target_pids: list[int] = []
    if is_watcher_running(paths) and paths.watcher_lock_file.is_file():
        try:
            raw_pid = paths.watcher_lock_file.read_text(encoding="utf-8").strip()
            if raw_pid:
                parsed = int(raw_pid)
                if _is_verified_pigmint_pid(parsed):
                    target_pids.append(parsed)
        except (OSError, ValueError):
            pass

        for holder_pid in _find_lock_holder_pids(paths):
            if holder_pid not in target_pids:
                target_pids.append(holder_pid)

        for pid in target_pids:
            try:
                os.kill(pid, signal.SIGTERM)
            except (ProcessLookupError, PermissionError, OSError):
                pass

    deadline = time.monotonic() + 1.5
    while time.monotonic() < deadline:
        if not is_watcher_running(paths):
            return True
        time.sleep(0.05)

    # Last resort: SIGKILL verified lock-holding pigmint watcher(s) that ignored SIGTERM
    if is_watcher_running(paths):
        kill_pids = list(dict.fromkeys([*target_pids, *_find_lock_holder_pids(paths)]))
        for pid in kill_pids:
            if _is_verified_pigmint_pid(pid):
                try:
                    os.kill(pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError, OSError):
                    pass
        kill_deadline = time.monotonic() + 0.5
        while time.monotonic() < kill_deadline:
            if not is_watcher_running(paths):
                return True
            time.sleep(0.05)

    return not is_watcher_running(paths)


def set_watcher_autostart(paths: PigmintPaths, enabled: bool) -> None:
    """Update or insert X-GNOME-Autostart-enabled in the user's autostart desktop file."""
    desktop = paths.config_dir.parent / "autostart" / "pigmint-watcher.desktop"
    if not desktop.is_file():
        return
    try:
        content = desktop.read_text(encoding="utf-8")
    except OSError:
        return
    target_line = f"X-GNOME-Autostart-enabled={'true' if enabled else 'false'}"
    lines = content.splitlines()
    updated = False
    new_lines = []
    for line in lines:
        if line.strip().startswith("X-GNOME-Autostart-enabled="):
            if not updated:
                new_lines.append(target_line)
                updated = True
        else:
            new_lines.append(line)
    if not updated:
        new_lines.append(target_line)
    tmp = desktop.with_name(f".{desktop.name}.pigmint-tmp")
    tmp.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
    tmp.replace(desktop)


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

        lock_fh.seek(0)
        lock_fh.truncate()
        lock_fh.write(f"{os.getpid()}\n")
        lock_fh.flush()

        cmd = ["gsettings", "monitor", schema, "picture-uri"]
        stdbuf = shutil.which("stdbuf")
        if stdbuf:
            cmd = [stdbuf, "-oL", *cmd]

        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=None,
                text=True,
                bufsize=1,
            )
        except OSError as exc:
            print(f"[pigmint-watch] Failed to start monitor ({cmd[0]}): {exc}", file=sys.stderr)
            try:
                fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
            lock_fh.close()
            return 1

        cond = threading.Condition()
        stop_requested = False
        pending_line: Optional[str] = None
        due_time: float = 0.0
        last_polled_uri: Optional[str] = None

        def _worker() -> None:
            nonlocal pending_line, last_polled_uri
            while True:
                do_poll = False
                raw: Optional[str] = None
                with cond:
                    while True:
                        if stop_requested:
                            return
                        if pending_line is None:
                            notified = cond.wait(timeout=2.0)
                            if stop_requested:
                                return
                            if not notified and pending_line is None:
                                do_poll = True
                                break
                            continue
                        remaining = due_time - time.monotonic()
                        if remaining <= 0:
                            raw = pending_line
                            pending_line = None
                            break
                        cond.wait(timeout=remaining)
                if do_poll:
                    try:
                        polled = self.engine.gsettings.get(schema, "picture-uri")
                        if polled and polled != last_polled_uri:
                            last_polled_uri = polled
                            applied = self.handle_uri_event(polled)
                            if applied:
                                print(
                                    f"[pigmint-watch] Applied theme for {parse_picture_uri(polled)}",
                                    flush=True,
                                )
                    except Exception:
                        pass
                    continue
                if raw is None:
                    continue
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

        previous_sigint = signal.getsignal(signal.SIGINT)
        previous_sigterm = signal.getsignal(signal.SIGTERM)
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
            signal.signal(signal.SIGINT, previous_sigint)
            signal.signal(signal.SIGTERM, previous_sigterm)
        if unexpected_exit:
            code = proc.poll()
            print(
                f"[pigmint-watch] gsettings monitor exited unexpectedly (returncode={code}); exiting for restart.",
                file=sys.stderr,
                flush=True,
            )
            return 1
        return 0
