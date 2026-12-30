# Pigmint

Dynamic wallpaper-to-system theme engine for **Linux Mint (Cinnamon)**, inspired by Omarchy's template architecture (`omacom/omarchy`) and Aether's perceptual OKLab palette extraction (`omacom/aether`), built specifically for Cinnamon, Mint-Y, Mint-Y folder icons, Ghostty, GNOME Terminal, Xed, Helium, Firefox, Chromium, and VS Code.

## Features

- **Perceptual OKLab / OKLCH Color Engine** (`pigmint/oklab.py`, `pigmint/palette.py`):
  - Weighted OKLab median-cut + k-means++ extraction with 9 modes (`auto`, `vibrant`, `pastel`, `muted`, `material`, `monochrome`, `analogous`, `complementary`, `triadic`).
  - Automatic dark/light detection and strict WCAG 2.1 contrast enforcement (`>= 7.0:1` body text, `>= 4.5:1` muted/UI/ANSI colors).
- **Full Linux Mint Integration**:
  - **Cinnamon Shell, GTK2/GTK3/GTK4, Libadwaita/Libadapta, Metacity**: Monotonic generation theming (`Pigmint-1`, `Pigmint-2`, ...) via perceptual OKLab remapping of `Mint-Y` / `Mint-Y-Dark`, so panel, menu, Nemo, Xed, and Muffin titlebars live-reload cleanly without restarting Cinnamon.
  - **Folder Icons (`Mint-Y`, `Mint-L`, `Mint-X`, & custom themes)**: Monotonic `Pigmint-Icons-<N>` auto-detecting your active Mint icon family (or explicitly chosen via `--icon-base` / GUI `Icon Base`), recoloring both PNG and SVG `places/` folder icons with C-level quantized Pillow recoloring + LRU hardlink cache and dynamic `Inherits=`.
  - **Terminals**: **Ghostty** (`~/.config/ghostty/themes/pigmint` + marker-bounded `config.ghostty`/`config` auto-wiring + live `SIGUSR2` reload across standard & Flatpak installs), **GNOME Terminal** (single-batch `dconf load` profile theming without renaming your existing profile), **Kitty** (`include pigmint.conf` + live `SIGUSR1` reload), **Alacritty** (safe `alacritty.toml` `[general].import` wiring), plus Tilix, WezTerm, and optional opt-in PTY OSC broadcast (`osc_broadcast = true`).
  - **Xed Text Editor**: Generates GtkSourceView `pigmint.xml` and sets `org.x.editor.preferences.editor scheme`.
  - **Browsers**:
    - **Helium / Chromium / Chrome / Brave / Edge**: Managed policy JSON (`BrowserThemeColor` + `BrowserColorScheme`) with live `--refresh-platform-policy --no-startup-window` reload (including AppImage & Flatpak), unpacked theme extension (`~/.local/share/pigmint/chromium-theme`), and atomic user-space `Preferences` (`user_color2` / `color_variant2` / `color_scheme2`).
    - **Firefox**: Marker-bounded `user.js`, `pigmint-chrome.css`, `pigmint-content.css` across standard & Flatpak profiles.
  - **Apps, Editors & Omarchy Themes**: **Antigravity App & CLI** (validated `~/.gemini/config/plugins/pigmint/` Dark+Light theme plugin + live CLI theme sync), **T3 Code** (live-watched `~/.t3/userdata/themes/pigmint.json` + safe `settings.json` sync), **VS Code / VSCodium** (`_watch: true` extension with comment-preserving JSONC updates), **Zed** (native `themes/pigmint.json` + comment-preserving `settings.json`), **Obsidian** (auto-discovered vault `.obsidian/snippets/pigmint.css`), **btop** (wired in `btop.conf` + live `SIGUSR2` reload), **qt5ct / qt6ct** (auto-activated under `[Appearance]`), **Neovim**, custom `~/.config/pigmint/templates/*.tpl` (`# pigmint-output: <path>`), `~/.config/pigmint/hooks.d/*`, and direct import of community **Omarchy** theme folders (`pigmint import-omarchy`).
- **Automatic Wallpaper Watcher & Cycling**: `pigmint watch` auto-rethemes on Cinnamon wallpaper changes; `pigmint next` and `pigmint random` cycle wallpapers (ideal for Cinnamon keyboard shortcuts).
- **Native GTK3 Studio GUI** (`pigmint gui` / `pigmint-gui`): Live interactive **All (Desktop) / Wallpaper / Files / Terminal / Browser** preview switcher, OKLab palette preview, full ±180° Hue Shift / Surface Tint / Saturation sliders, click-to-copy & right-click-to-set-accent swatches, a keyboard-accessible wallpaper gallery with filtering (`Ctrl+F`), Shuffle, Saved Themes (`Save` applies & sets wallpaper, `Load`, `Delete`, `Import…`), Icon Base selector, and keyboard shortcuts (`Ctrl+O`, `Ctrl+F`, `Ctrl+R`, `Ctrl+S`, `Ctrl+I`, `Ctrl+Z`, `Ctrl+Enter`). Palette recomputes are coalesced during slider drags, Auto-Watch runs without freezing the UI, and Studio prevents closing during system writes.
- **Safe One-Command Restore** (`pigmint reset`): Restores pre-Pigmint GSettings, GNOME Terminal, VS Code, and Helium/Chromium snapshots, clears managed browser policies, removes marker blocks & generated themes, and preserves `backup.json` if any GSettings restore fails.

## Installation on Linux Mint

```bash
# Installs Pigmint, its app icon, Mint launchers, and the live Helium/Chromium policy helper by default
./install.sh

# Skip the optional sudoers browser policy helper
./install.sh --no-browser-policy
```

## Usage

```bash
# Preview extracted palette in terminal
pigmint preview /path/to/wallpaper.jpg

# Apply wallpaper & generate full Mint theme (with optional hue shift)
pigmint apply /path/to/wallpaper.jpg --extract vibrant --tint 0.45 --hue-shift 15

# Cycle wallpapers (bind to a Cinnamon shortcut like Super+Shift+W)
pigmint next
pigmint random
pigmint random --accent '#ff6633'

# Inspect history and saved themes from scripts
pigmint history --json
pigmint list --json

# Import and apply any community Omarchy theme folder or colors.toml
pigmint import-omarchy /path/to/omarchy-theme-dir

# Keep current wallpaper, apply theme only
pigmint apply /path/to/wallpaper.jpg --no-wallpaper

# Launch GTK3 studio GUI
pigmint gui

# Watch Mint wallpaper changes continuously
pigmint watch

# Restore original Linux Mint defaults
pigmint reset
```

When tuning options are omitted, `apply`, `preview`, `export`, `next`, and `random` use your saved `config.toml` values. Explicit CLI options take precedence.

## Isolated Testing in Linux Mint 22.3 Docker Container

Run all host unit tests (isolated in `tmp_path`, zero host modifications):

```bash
pytest -v tests/test_oklab.py tests/test_palette.py tests/test_templates.py tests/test_targets_unit.py tests/test_reliability.py
```

Build and run the full end-to-end test suite inside a real Linux Mint 22.3 Cinnamon container (`linuxmintd/mint22.3-amd64` + Xvfb + Cinnamon + Nemo + GNOME Terminal + Xed + Firefox + Pigmint GUI):

```bash
./docker/run-e2e.sh
```

### Interactive Linux Mint Desktop Over the Network (noVNC)

On a headless host, launch the Linux Mint 22.3 Cinnamon container with noVNC and open it from any browser on another machine:

```bash
# Expose on LAN / Tailscale (add --password <secret> on shared networks)
./docker/run-vnc.sh --password mysecret

# Or run detached in the background
./docker/run-vnc.sh --detach --password mysecret

# Or bind localhost-only and forward safely over SSH:
./docker/run-vnc.sh --localhost-only
# From your laptop/desktop:
#   ssh -L 6080:localhost:6080 <user>@<headless-host-ip>
#   then open http://localhost:6080/vnc.html?autoconnect=true&resize=scale

# Stop the background container
./docker/run-vnc.sh --stop
```
