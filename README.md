# Pigmint

**Dynamic wallpaper-to-system theme studio for Linux Mint (Cinnamon).**

Pick any wallpaper and Pigmint extracts a perceptually balanced OKLab/OKLCH palette and themes your entire Cinnamon desktop — panel, GTK2/GTK3/GTK4 apps, Metacity window frames, Mint folder icons, terminals, browsers, editors, and AI coding tools — in under a second, with safe one-command restore.

Inspired by [Omarchy](https://github.com/basecamp/omarchy)'s template architecture and [Aether](https://github.com/bjarneo/aether)'s perceptual OKLab palette extraction, engineered specifically for Linux Mint.

![Pigmint Theme Studio — Dark Mode (Dusk Skyline)](docs/screenshots/pigmint-studio-dark.png)

![Pigmint Theme Studio — Light Mode (Kanagawa Wave)](docs/screenshots/pigmint-studio-light.png)

---

## Highlights

- **Perceptual OKLab / OKLCH Color Engine** — 16-cluster weighted median-cut + k-means++ with hue-cohesive atmospheric backdrop detection, focal-highlight accent scoring, true monochrome/B&W handling, atmospheric tinted foregrounds, and strict WCAG 2.1 contrast enforcement (`>= 8.5:1` body text, `>= 4.5:1` muted/UI/ANSI colors).
- **9 Extraction Modes + Live Tuning** — `auto`, `vibrant`, `pastel`, `muted`, `material`, `monochrome`, `analogous`, `complementary`, `triadic`, plus real-time **Surface Tint**, **Saturation**, **±180° Hue Shift**, and **Custom Accent** controls.
- **Native GTK3 Theme Studio (`pigmint-gui`)** — Interactive **All (Desktop) / Wallpaper / Files / Terminal / Browser** live preview, WebP/PNG/JPEG wallpaper filmstrip with instant search (`Ctrl+F`), Shuffle (`Ctrl+R`), Saved Themes, Omarchy folder import (`Ctrl+I`), Icon Base picker, and Auto-Watch toggle.
- **Instant Live Reload Without Restarting Cinnamon** — Monotonic generation theming (`Pigmint-1`, `Pigmint-2`, …) reloads Cinnamon, Nemo, GTK3/GTK4, and Muffin cleanly on the fly, backed by an LRU hardlink cache for sub-second re-applies.
- **Omarchy Compatible** — Import any community Omarchy theme folder or `colors.toml` (`pigmint import-omarchy`), or export your own (`pigmint export`).
- **Safe One-Command Restore** — `pigmint reset` restores pre-Pigmint GSettings, terminal profiles, browser preferences/policies, VS Code, T3 Code, and Antigravity snapshots.

---

## Supported Apps & Targets

| Category | Targets | How Pigmint Themes Them |
| --- | --- | --- |
| **Desktop & UI** | Cinnamon Shell, GTK2/3/4, Libadwaita, Metacity | Perceptual OKLab remapping of `Mint-Y` / `Mint-Y-Dark` with live monotonic reload |
| **Folder Icons** | `Mint-Y`, `Mint-L`, `Mint-X`, Humanity, custom themes | Auto-detects active icon family (or `--icon-base`), recolors PNG + SVG `places/` icons with LRU hardlink cache |
| **Browsers** | Helium, Chromium, Chrome, Brave, Edge | Calibrated managed `BrowserThemeColor` policy + live `--refresh-platform-policy` reload (native, AppImage, Flatpak) + `Preferences` fallback |
| **Browsers** | Firefox (native & Flatpak) | Marker-bounded `user.js`, `pigmint-chrome.css`, `pigmint-content.css` |
| **Terminals** | Ghostty, GNOME Terminal, Kitty, Alacritty, Tilix, WezTerm | Single-batch `dconf load` for GNOME Terminal; live `SIGUSR2`/`SIGUSR1` reload for Ghostty & Kitty; optional PTY OSC broadcast |
| **Editors & IDEs** | Xed, VS Code, VSCodium, Zed, Neovim | GtkSourceView scheme for Xed; comment-preserving JSONC updates & live `_watch` themes for VS Code/Zed |
| **AI Coding Tools** | T3 Code, Google Antigravity App & CLI | Live-watched `~/.t3/userdata/themes/pigmint.json`; validated `~/.gemini/config/plugins/pigmint/` Dark+Light plugin + CLI scheme |
| **Apps & Hooks** | Obsidian, btop, qt5ct, qt6ct, custom templates & hooks | Auto-discovered Obsidian vaults; live `SIGUSR2` for btop; `~/.config/pigmint/templates/*.tpl` & `~/.config/pigmint/hooks.d/*` |

---

## Quick Install (Linux Mint 21 / 22)

```bash
git clone https://github.com/yonisirote/pigmint.git
cd pigmint
./install.sh
```

`install.sh` installs Pigmint for your user, registers the **Pigmint Theme Studio** app launcher & icon, sets up the optional Auto-Watch autostart entry, and installs the small privileged helper `/usr/local/bin/pigmint-browser-policy` so Helium/Chromium update live when you change themes. Pass `--no-browser-policy` to skip the sudo step.

Verify your environment and detected apps anytime:

```bash
pigmint doctor
```

---

## Usage

```bash
# Launch the GTK3 Studio GUI
pigmint-gui

# Check environment, Mint themes, browser policy helper, and detected apps
pigmint doctor

# Preview extracted palette swatches in your terminal
pigmint preview /path/to/wallpaper.jpg

# Apply a wallpaper and theme your entire Mint desktop
pigmint apply /path/to/wallpaper.jpg
pigmint apply /path/to/wallpaper.jpg --extract vibrant --tint 0.50 --hue-shift 15
pigmint apply /path/to/wallpaper.jpg --icon-base Mint-L --no-wallpaper

# Cycle wallpapers (great for a Cinnamon keyboard shortcut like Super+Shift+W)
pigmint next
pigmint random

# Import and apply any community Omarchy theme folder or colors.toml
pigmint import-omarchy /path/to/omarchy-theme

# Save, load, list, delete, or undo themes
pigmint save my-favorite
pigmint list
pigmint load my-favorite
pigmint undo

# Export Omarchy-compatible colors.toml & palette.json
pigmint export /path/to/wallpaper.jpg --out ./my-theme

# Auto-retheme whenever Cinnamon's wallpaper changes
pigmint watch

# Restore your original pre-Pigmint Linux Mint settings
pigmint reset
```

### Studio Keyboard Shortcuts

| Shortcut | Action |
| --- | --- |
| `Ctrl+O` | Choose wallpaper image |
| `Ctrl+F` | Filter wallpaper gallery |
| `Ctrl+R` | Shuffle random wallpaper |
| `Ctrl+Enter` | Apply current theme |
| `Ctrl+S` | Apply & save theme |
| `Ctrl+I` | Import Omarchy theme / `colors.toml` |
| `Ctrl+Z` | Undo to previous theme |

---

## Uninstall

```bash
./uninstall.sh
```

`uninstall.sh` stops the watcher, runs `pigmint reset` to restore your original Mint settings (pass `--keep-theme` to skip reset), removes launchers, icons, and the optional browser policy helper, and uninstalls the package. Your saved themes in `~/.local/share/pigmint` are preserved unless you pass `--purge`.

---

## Development & Isolated Docker Testing

Run the host unit test suite (100% isolated in `tmp_path`, zero host changes):

```bash
pytest -v tests/test_oklab.py tests/test_palette.py tests/test_templates.py tests/test_targets_unit.py tests/test_reliability.py
```

Build and run the full end-to-end test suite inside a real **Linux Mint 22.3 Cinnamon** Docker container (`Xvfb` + Cinnamon + Nemo + GNOME Terminal + Xed + Firefox + Chromium + Pigmint GUI):

```bash
./docker/run-e2e.sh
```

Launch an interactive Linux Mint 22.3 desktop over noVNC:

```bash
./docker/run-vnc.sh --password mysecret
# Stop when finished:
./docker/run-vnc.sh --stop
```

## License

[MIT](LICENSE)
