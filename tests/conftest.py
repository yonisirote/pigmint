"""Shared fixtures and procedural test wallpapers for Pigmint tests."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Tuple

import pytest
from PIL import Image, ImageDraw

from pigmint.gsettings import FakeGSettingsClient
from pigmint.state import PigmintPaths


def generate_sunset_cyber(path: Path, size: Tuple[int, int] = (640, 360)) -> Path:
    """Dark indigo/purple night gradient with a vibrant coral-orange sunset horizon."""
    w, h = size
    img = Image.new("RGB", (w, h))
    px = img.load()
    for y in range(h):
        t = y / max(1, h - 1)
        if t < 0.62:
            # Deep violet-indigo sky
            k = t / 0.62
            r = int(14 + 42 * k)
            g = int(12 + 18 * k)
            b = int(38 + 52 * k)
        else:
            # Warm horizon glow
            k = (t - 0.62) / 0.38
            r = int(56 + 190 * (1 - abs(k - 0.25)))
            g = int(30 + 82 * (1 - k))
            b = int(55 * (1 - k) + 28)
        r = max(0, min(255, r))
        g = max(0, min(255, g))
        b = max(0, min(255, b))
        for x in range(w):
            px[x, y] = (r, g, b)

    draw = ImageDraw.Draw(img)
    cx, cy, rad = w // 2, int(h * 0.54), int(h * 0.20)
    draw.ellipse((cx - rad, cy - rad, cx + rad, cy + rad), fill=(255, 110, 64))
    img.save(path, format="PNG")
    return path


def generate_ocean_forest(path: Path, size: Tuple[int, int] = (640, 360)) -> Path:
    """Deep pine-abyss dark background with vibrant cyan/teal aurora accents."""
    w, h = size
    img = Image.new("RGB", (w, h))
    px = img.load()
    for y in range(h):
        t = y / max(1, h - 1)
        r = int(10 + 14 * t)
        g = int(28 + 58 * (1 - abs(t - 0.45)))
        b = int(38 + 72 * (1 - abs(t - 0.4)))
        for x in range(w):
            px[x, y] = (r, g, b)
    draw = ImageDraw.Draw(img)
    draw.polygon([(0, int(h * 0.35)), (w // 2, int(h * 0.20)), (w, int(h * 0.38)), (w, int(h * 0.55)), (0, int(h * 0.50))], fill=(34, 211, 188))
    img.save(path, format="PNG")
    return path


def generate_nordic_snow(path: Path, size: Tuple[int, int] = (640, 360)) -> Path:
    """Bright icy winter landscape (auto-detects light mode) with crisp arctic blue accent."""
    w, h = size
    img = Image.new("RGB", (w, h))
    px = img.load()
    for y in range(h):
        t = y / max(1, h - 1)
        r = int(222 + 24 * t)
        g = int(232 + 16 * t)
        b = int(246 + 6 * t)
        for x in range(w):
            px[x, y] = (min(255, r), min(255, g), min(255, b))
    draw = ImageDraw.Draw(img)
    draw.polygon([(0, h), (int(w * 0.35), int(h * 0.48)), (int(w * 0.7), h)], fill=(65, 132, 224))
    draw.polygon([(int(w * 0.45), h), (int(w * 0.78), int(h * 0.54)), (w, h)], fill=(96, 158, 232))
    img.save(path, format="PNG")
    return path


@pytest.fixture
def sample_wallpapers(tmp_path: Path) -> dict[str, Path]:
    wp_dir = tmp_path / "wallpapers"
    wp_dir.mkdir()
    return {
        "sunset_cyber": generate_sunset_cyber(wp_dir / "sunset_cyber.png"),
        "ocean_forest": generate_ocean_forest(wp_dir / "ocean_forest.png"),
        "nordic_snow": generate_nordic_snow(wp_dir / "nordic_snow.png"),
    }


@pytest.fixture
def isolated_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> PigmintPaths:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(home / ".local" / "state"))
    monkeypatch.setenv("XDG_DATA_HOME", str(home / ".local" / "share"))
    monkeypatch.setenv("PIGMINT_CHROMIUM_POLICY_DIRS", str(tmp_path / "etc_chromium_policy"))
    paths = PigmintPaths.from_env(home_override=home)
    paths.ensure_dirs()
    return paths


@pytest.fixture
def fake_gsettings() -> FakeGSettingsClient:
    return FakeGSettingsClient()


@pytest.fixture
def synthetic_mint_themes(tmp_path: Path) -> Path:
    sys_themes = tmp_path / "sys_themes"
    for variant, bg_hex in (("Mint-Y-Dark", "#222226"), ("Mint-Y", "#ebebed")):
        base = sys_themes / variant
        (base / "cinnamon").mkdir(parents=True)
        (base / "gtk-3.0" / "assets").mkdir(parents=True)
        (base / "gtk-4.0" / "assets").mkdir(parents=True)
        (base / "metacity-1").mkdir(parents=True)

        (base / "cinnamon" / "cinnamon.css").write_text(
            f".panel-top {{ background-color: {bg_hex}; box-shadow: 0 2px 4px rgba(0, 0, 0, 0.45); }}\n"
            ".menu-selected { background-color: #35a854; color: #ffffff; }\n"
            ".osd-error { color: #e82127; }\n",
            encoding="utf-8",
        )
        (base / "gtk-3.0" / "gtk.css").write_text(
            f"@define-color accent #35a854;\nwindow {{ background-color: {bg_hex}; }}\n",
            encoding="utf-8",
        )
        (base / "gtk-4.0" / "gtk.css").write_text(
            f"@define-color accent_bg_color #35a854;\n@define-color window_bg_color {bg_hex};\n",
            encoding="utf-8",
        )
        (base / "metacity-1" / "metacity-theme-3.xml").write_text(
            '<metacity_theme><constant name="C_acc" value="#35a854"/></metacity_theme>\n',
            encoding="utf-8",
        )
        # Green asset PNG to verify pixel recoloring
        asset = Image.new("RGBA", (8, 8), (53, 168, 84, 255))
        asset.save(base / "gtk-3.0" / "assets" / "check.png")
    return sys_themes


@pytest.fixture
def synthetic_mint_icons(tmp_path: Path) -> Path:
    sys_icons = tmp_path / "sys_icons"
    places16 = sys_icons / "Mint-Y" / "places" / "16"
    places48 = sys_icons / "Mint-Y" / "places" / "48"
    places48_2x = sys_icons / "Mint-Y" / "places" / "48@2x"
    places16.mkdir(parents=True)
    places48.mkdir(parents=True)
    places48_2x.mkdir(parents=True)

    for d, sz in ((places16, 16), (places48, 48), (places48_2x, 96)):
        folder = Image.new("RGBA", (sz, sz), (110, 178, 92, 255))
        folder.save(d / "folder.png")
        os.symlink("folder.png", d / "inode-directory.png")
    return sys_icons
