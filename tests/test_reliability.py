"""Regression tests for state recovery, Studio behavior, and CLI consistency."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

import pytest

import pigmint.engine as engine_module
import pigmint.gui as gui_module
from pigmint.cli import _build_parser, main
from pigmint.config import DEFAULT_TARGETS, PigmintConfig
from pigmint.engine import PigmintEngine
from pigmint.gsettings import FakeGSettingsClient
from pigmint.gui import PigmintWindow, _clamp_hue_shift, _wallpaper_matches_query
from pigmint.palette import extract_palette
from pigmint.state import (
    PigmintPaths,
    load_backup,
    load_history,
    load_state,
    save_history,
)
from pigmint.targets.apps import run_user_hooks
from pigmint.targets.base import TargetContext, TargetResult


def test_state_and_history_recover_from_valid_json_with_wrong_shapes(
    isolated_paths: PigmintPaths,
) -> None:
    isolated_paths.state_file.write_text("[]\n", encoding="utf-8")
    state = load_state(isolated_paths)
    assert state["generation"] == 0
    assert state["active_slot"] == "B"
    assert state["wallpaper"] is None

    isolated_paths.state_file.write_text('{"generation": 7, "custom": true}\n', encoding="utf-8")
    state = load_state(isolated_paths)
    assert state["generation"] == 7
    assert state["custom"] is True
    assert state["active_theme_name"] is None

    isolated_paths.history_file.write_text(
        '[{"wallpaper": "one.png"}, null, 42, "bad", {"wallpaper": "two.png"}]\n',
        encoding="utf-8",
    )
    assert load_history(isolated_paths) == [
        {"wallpaper": "one.png"},
        {"wallpaper": "two.png"},
    ]


def test_invalid_utf8_state_files_fall_back_safely(isolated_paths: PigmintPaths) -> None:
    for path in (
        isolated_paths.state_file,
        isolated_paths.history_file,
        isolated_paths.backup_file,
    ):
        path.write_bytes(b"\xff\xfe")
    assert load_state(isolated_paths)["generation"] == 0
    assert load_history(isolated_paths) == []
    assert load_backup(isolated_paths) is None


def test_non_finite_config_values_use_safe_defaults(tmp_path: Path) -> None:
    config_path = tmp_path / "config.toml"
    config_path.write_text(
        'mode = "dark"\n'
        "surface_tint = nan\n"
        "saturation = -inf\n"
        "hue_shift = inf\n"
        "watch_debounce_ms = inf\n",
        encoding="utf-8",
    )
    config = PigmintConfig.load(config_path)
    assert config.mode == "dark"
    assert config.surface_tint == pytest.approx(0.45)
    assert config.saturation == pytest.approx(1.0)
    assert config.hue_shift == 0.0
    assert config.watch_debounce_ms == 400


def test_undo_restores_hue_accent_and_icon_base_from_history(
    sample_wallpapers: dict[str, Path],
    isolated_paths: PigmintPaths,
    fake_gsettings: FakeGSettingsClient,
) -> None:
    # Disable system targets so this test focuses on palette/history orchestration.
    config = PigmintConfig(targets={name: name == "wallpaper" for name in DEFAULT_TARGETS})
    engine = PigmintEngine(paths=isolated_paths, config=config, gsettings=fake_gsettings)

    first = engine.apply(
        sample_wallpapers["sunset_cyber"],
        mode="dark",
        extract_mode="vibrant",
        surface_tint=0.62,
        saturation=1.3,
        hue_shift=135.0,
        accent_override="#ff4466",
        icon_base="Mint-X",
    )
    assert first.ok
    engine.apply(
        sample_wallpapers["nordic_snow"],
        mode="light",
        surface_tint=0.2,
        saturation=0.8,
        hue_shift=-45.0,
        icon_base="Mint-L",
    )

    history = engine.get_history()
    assert history[1]["hue_shift"] == 135.0
    assert history[1]["icon_base"] == "Mint-X"

    restored = engine.undo()
    assert restored is not None
    assert restored.palette.wallpaper == first.palette.wallpaper
    assert restored.palette.mode == "dark"
    assert restored.palette.extract_mode == "vibrant"
    assert restored.palette.surface_tint == pytest.approx(0.62)
    assert restored.palette.saturation == pytest.approx(1.3)
    assert restored.palette.hue_shift == pytest.approx(135.0)
    assert restored.palette.accent == first.palette.accent
    assert load_state(isolated_paths)["icon_base"] == "Mint-X"


def test_empty_target_selection_fails_without_recording_active_state(
    sample_wallpapers: dict[str, Path],
    isolated_paths: PigmintPaths,
    fake_gsettings: FakeGSettingsClient,
) -> None:
    config = PigmintConfig(targets={name: name == "wallpaper" for name in DEFAULT_TARGETS})
    engine = PigmintEngine(paths=isolated_paths, config=config, gsettings=fake_gsettings)
    report = engine.apply(sample_wallpapers["sunset_cyber"], only_targets=())
    assert not report.ok
    assert report.results[0].name == "targets"
    assert engine.get_history() == []
    assert load_state(isolated_paths)["wallpaper"] is None
    assert not isolated_paths.backup_file.exists()
    assert not (isolated_paths.current_dir / "colors.toml").exists()


def test_consecutive_cycle_calls_share_selection_and_apply_lock(
    sample_wallpapers: dict[str, Path],
    isolated_paths: PigmintPaths,
    fake_gsettings: FakeGSettingsClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first = tmp_path / "a.png"
    second = tmp_path / "b.png"
    first.write_bytes(sample_wallpapers["sunset_cyber"].read_bytes())
    second.write_bytes(sample_wallpapers["nordic_snow"].read_bytes())
    config = PigmintConfig(
        extra_wallpapers=[str(first), str(second)],
        targets={name: name == "wallpaper" for name in DEFAULT_TARGETS},
    )
    engine = PigmintEngine(paths=isolated_paths, config=config, gsettings=fake_gsettings)
    monkeypatch.setattr("pigmint.engine._SYSTEM_BACKGROUNDS_DIR", tmp_path / "missing")
    assert engine.apply(first).ok

    original_extract = engine.extract
    extraction_started = threading.Event()
    release_extraction = threading.Event()
    first_call = True

    def blocking_extract(*args: Any, **kwargs: Any):
        nonlocal first_call
        if first_call:
            first_call = False
            extraction_started.set()
            assert release_extraction.wait(timeout=3)
        return original_extract(*args, **kwargs)

    monkeypatch.setattr(engine, "extract", blocking_extract)
    reports: list[Any] = []
    errors: list[BaseException] = []

    def run_cycle() -> None:
        try:
            reports.append(engine.cycle_wallpaper())
        except BaseException as exc:
            errors.append(exc)

    thread_one = threading.Thread(target=run_cycle)
    thread_one.start()
    assert extraction_started.wait(timeout=2)
    thread_two = threading.Thread(target=run_cycle)
    thread_two.start()
    release_extraction.set()
    thread_one.join(timeout=5)
    thread_two.join(timeout=5)
    assert not thread_one.is_alive() and not thread_two.is_alive()
    assert not errors
    assert [Path(report.palette.wallpaper) for report in reports] == [second, first]


def test_import_omarchy_resolves_relative_wallpaper_from_theme_directory(
    sample_wallpapers: dict[str, Path],
    isolated_paths: PigmintPaths,
    fake_gsettings: FakeGSettingsClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    theme_dir = tmp_path / "theme"
    backgrounds = theme_dir / "backgrounds"
    backgrounds.mkdir(parents=True)
    chosen = backgrounds / "z.png"
    chosen.write_bytes(sample_wallpapers["nordic_snow"].read_bytes())
    (backgrounds / "a.png").write_bytes(sample_wallpapers["sunset_cyber"].read_bytes())
    (theme_dir / "colors.toml").write_text(
        'accent = "#7aa2f7"\n'
        'background = "#1a1b26"\n'
        'foreground = "#c0caf5"\n'
        'wallpaper = "backgrounds/z.png"\n',
        encoding="utf-8",
    )
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    config = PigmintConfig(targets={name: False for name in DEFAULT_TARGETS})
    engine = PigmintEngine(paths=isolated_paths, config=config, gsettings=fake_gsettings)

    report = engine.import_omarchy(theme_dir, dry_run=True)
    assert Path(report.palette.wallpaper) == chosen.resolve()


def test_reset_clears_active_blueprint_and_blocks_stale_save(
    sample_wallpapers: dict[str, Path],
    isolated_paths: PigmintPaths,
    fake_gsettings: FakeGSettingsClient,
) -> None:
    config = PigmintConfig(targets={name: name == "wallpaper" for name in DEFAULT_TARGETS})
    engine = PigmintEngine(paths=isolated_paths, config=config, gsettings=fake_gsettings)
    assert engine.apply(sample_wallpapers["sunset_cyber"]).ok
    assert (isolated_paths.current_dir / "colors.toml").is_file()

    result = engine.reset()
    assert result["restore_failures"] == []
    assert not (isolated_paths.current_dir / "colors.toml").exists()
    assert load_state(isolated_paths)["applied_at"] is None
    with pytest.raises(RuntimeError, match="No active Pigmint theme"):
        engine.save_theme("after-reset")


def test_partial_apply_is_marked_and_cannot_be_saved_as_active_theme(
    sample_wallpapers: dict[str, Path],
    isolated_paths: PigmintPaths,
    fake_gsettings: FakeGSettingsClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = PigmintConfig(targets={name: name == "wallpaper" for name in DEFAULT_TARGETS})
    engine = PigmintEngine(paths=isolated_paths, config=config, gsettings=fake_gsettings)
    assert engine.apply(sample_wallpapers["sunset_cyber"]).ok
    monkeypatch.setitem(
        engine_module._TARGET_FUNCS,
        "wallpaper",
        lambda _ctx: TargetResult(name="wallpaper", status="failed", message="simulated"),
    )

    report = engine.apply(sample_wallpapers["nordic_snow"])
    assert not report.ok
    state = load_state(isolated_paths)
    assert Path(state["wallpaper"]) == sample_wallpapers["sunset_cyber"]
    assert state["last_apply_ok"] is False
    assert state["failed_targets"] == ["wallpaper"]
    assert Path(state["last_attempt_wallpaper"]) == sample_wallpapers["nordic_snow"]
    with pytest.raises(RuntimeError, match="did not complete successfully"):
        engine.save_theme("inconsistent")


def test_saved_theme_names_cannot_alias_by_stripping_characters(
    isolated_paths: PigmintPaths,
    fake_gsettings: FakeGSettingsClient,
) -> None:
    engine = PigmintEngine(paths=isolated_paths, config=PigmintConfig(), gsettings=fake_gsettings)
    for invalid in ("f/oo", "foo!", "../foo", " leading"):
        with pytest.raises(ValueError, match="Invalid theme name"):
            engine.save_theme(invalid)


def test_unreadable_hooks_directory_does_not_abort_apply(
    sample_wallpapers: dict[str, Path],
    isolated_paths: PigmintPaths,
    fake_gsettings: FakeGSettingsClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    palette = extract_palette(sample_wallpapers["sunset_cyber"])
    ctx = TargetContext(
        palette=palette,
        paths=isolated_paths,
        config=PigmintConfig(),
        gsettings=fake_gsettings,
        slot="1",
        icon_slot="1",
    )
    original_iterdir = Path.iterdir

    def fail_for_hooks(path: Path):
        if path == isolated_paths.hooks_dir:
            raise PermissionError("hooks are unreadable")
        return original_iterdir(path)

    monkeypatch.setattr(Path, "iterdir", fail_for_hooks)
    assert run_user_hooks(ctx) == 0


def test_cli_preview_export_and_cycle_parser_defaults() -> None:
    parser = _build_parser()
    preview = parser.parse_args(["preview", "wallpaper.png"])
    export = parser.parse_args(["export", "wallpaper.png", "--out", "out"])
    for args in (preview, export):
        assert args.mode is None
        assert args.extract is None
        assert args.tint is None
        assert args.saturation is None
        assert args.hue_shift is None

    random_args = parser.parse_args(["random", "--accent", "#ff6633"])
    assert random_args.accent == "#ff6633"


def test_history_and_saved_theme_list_json_output(
    isolated_paths: PigmintPaths,
    capsys: pytest.CaptureFixture[str],
) -> None:
    save_history(isolated_paths, [{"wallpaper": "one.png", "mode": "dark"}])
    assert main(["history", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == [
        {"wallpaper": "one.png", "mode": "dark"}
    ]

    theme = isolated_paths.saved_themes_dir / "Example"
    theme.mkdir(parents=True)
    (theme / "colors.toml").write_text("accent = '#ffffff'\n", encoding="utf-8")
    assert main(["list", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == ["Example"]


def test_gui_hue_range_and_wallpaper_filter_helpers(tmp_path: Path) -> None:
    assert _clamp_hue_shift(135) == 135.0
    assert _clamp_hue_shift(-135) == -135.0
    assert _clamp_hue_shift(999) == 180.0
    assert _clamp_hue_shift(-999) == -180.0

    wallpaper = tmp_path / "Summer" / "Ocean Blue.png"
    assert _wallpaper_matches_query(wallpaper, "summer ocean")
    assert _wallpaper_matches_query(wallpaper, "BLUE")
    assert not _wallpaper_matches_query(wallpaper, "forest")


def test_close_is_blocked_while_system_operation_or_watch_toggle_is_busy() -> None:
    window = object.__new__(PigmintWindow)
    window._busy = True
    window._watch_busy = False
    statuses: list[str] = []
    window._set_status = lambda text, tooltip=None: statuses.append(text)  # type: ignore[method-assign]

    assert window._on_delete_event(object(), object()) is True
    assert statuses and "wait" in statuses[-1].lower()

    window._busy = False
    window._watch_busy = True
    assert window._on_delete_event(object(), object()) is True

    window._watch_busy = False
    assert window._on_delete_event(object(), object()) is False


class _FakeScale:
    def __init__(self, value: float) -> None:
        self.value = value

    def get_value(self) -> float:
        return self.value


class _FakeCombo:
    def get_active_text(self) -> str:
        return "auto"


class _CoalescingEngine:
    def __init__(self) -> None:
        self.calls: list[float] = []
        self.first_started = threading.Event()
        self.release_first = threading.Event()
        self.second_finished = threading.Event()

    def extract(
        self,
        _wallpaper: Path,
        mode: str,
        extract_mode: str,
        surface_tint: float,
        saturation: float,
        accent_override: str | None,
        hue_shift: float,
    ) -> object:
        self.calls.append(hue_shift)
        if len(self.calls) == 1:
            self.first_started.set()
            assert self.release_first.wait(timeout=3)
        elif len(self.calls) == 2:
            self.second_finished.set()
        return object()


class _IdleGLib:
    @staticmethod
    def idle_add(_callback: Any, *_args: Any) -> int:
        return 1


def test_palette_recompute_coalesces_rapid_changes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    wallpaper = tmp_path / "wallpaper.png"
    wallpaper.touch()
    engine = _CoalescingEngine()
    window = object.__new__(PigmintWindow)
    window.engine = engine
    window.current_wallpaper = wallpaper
    window._destroyed = False
    window._recompute_timer_id = None
    window._extract_gen = 0
    window._extract_lock = threading.Lock()
    window._extract_pending = None
    window._extract_worker_running = False
    window.extract_combo = _FakeCombo()
    window.tint_scale = _FakeScale(0.45)
    window.sat_scale = _FakeScale(1.0)
    window.hue_scale = _FakeScale(0.0)
    window._cancel_recompute_timer = lambda: None  # type: ignore[method-assign]
    window._selected_mode = lambda: "auto"  # type: ignore[method-assign]
    window._selected_accent_override = lambda: None  # type: ignore[method-assign]
    window._set_status = lambda *_args, **_kwargs: None  # type: ignore[method-assign]
    monkeypatch.setattr(gui_module, "GLib", _IdleGLib)

    try:
        window._recompute_palette()
        assert engine.first_started.wait(timeout=2)
        for hue in (15.0, 45.0, 90.0, 135.0, 180.0):
            window.hue_scale.value = hue
            window._recompute_palette()
        assert window._extract_worker_running
        engine.release_first.set()
        assert engine.second_finished.wait(timeout=2)
        deadline = time.monotonic() + 2
        while window._extract_worker_running and time.monotonic() < deadline:
            time.sleep(0.005)
        assert not window._extract_worker_running
        assert engine.calls == [0.0, 180.0]
    finally:
        engine.release_first.set()


class _FakeSwitch:
    def __init__(self, active: bool) -> None:
        self.active = active
        self.sensitive = True

    def get_active(self) -> bool:
        return self.active

    def set_active(self, active: bool) -> None:
        self.active = active

    def set_sensitive(self, sensitive: bool) -> None:
        self.sensitive = sensitive


class _ImmediateGLib(_IdleGLib):
    @staticmethod
    def idle_add(callback: Any, *args: Any) -> int:
        callback(*args)
        return 1


def test_watch_start_failure_rolls_back_switch_and_autostart(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    window = object.__new__(PigmintWindow)
    window.paths = object()
    window._watch_guard = False
    window._watch_busy = False
    window._watch_proc = None
    window._busy = False
    window._destroyed = False
    finished = threading.Event()
    statuses: list[str] = []

    def set_status(text: str, _tooltip: str | None = None) -> None:
        statuses.append(text)
        if text.startswith("Could not start"):
            finished.set()

    window._set_status = set_status  # type: ignore[method-assign]
    autostart_calls: list[bool] = []
    monkeypatch.setattr(gui_module, "GLib", _ImmediateGLib)
    monkeypatch.setattr(gui_module, "_start_watcher_background", lambda _paths: False)
    monkeypatch.setattr(gui_module, "is_watcher_running", lambda _paths: False)
    monkeypatch.setattr(
        gui_module,
        "_set_watcher_autostart",
        lambda _paths, enabled: autostart_calls.append(enabled),
    )
    switch = _FakeSwitch(True)

    window._on_watch_toggled(switch, object())
    assert finished.wait(timeout=2)
    assert autostart_calls == [True, False]
    assert switch.active is False
    assert switch.sensitive is True
    assert window._watch_busy is False
    assert "did not start" in statuses[-1]
