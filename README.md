# Pigmint

Dynamic wallpaper-to-system theme engine for **Linux Mint (Cinnamon)**, inspired by Omarchy's template architecture (`omacom/omarchy`) and Aether's perceptual OKLab palette extraction (`omacom/aether`), built specifically for Cinnamon, Mint-Y, Mint-Y folder icons, Ghostty, GNOME Terminal, Xed, Helium, Firefox, Chromium, and VS Code.

## Features

- **Perceptual OKLab / OKLCH Color Engine** (`pigmint/oklab.py`, `pigmint/palette.py`):
  - Weighted OKLab median-cut + k-means++ extraction with 9 modes (`auto`, `vibrant`, `pastel`, `muted`, `material`, `monochrome`, `analogous`, `complementary`, `triadic`).
  - Automatic dark/light detection and strict WCAG 2.1 contrast enforcement (`>= 7.0:1` body text, `>= 4.5:1` muted/UI/ANSI colors).
- **Full Linux Mint Integration**:
  - **Cinnamon Shell, GTK2/GTK3/GTK4, Libadwaita/Libadapta, Metacity**: Monotonic generation theming (`Pigmint-1`, `Pigmint-2`, ...) via perceptual OKLab remapping of `Mint-Y` / `Mint-Y-Dark`, so panel, menu, Nemo, Xed, and Muffin titlebars live-reload cleanly without restarting Cinnamon.
  - **Mint-Y Folder Icons**: Monotonic `Pigmint-Icons-<N>` inheriting `Mint-Y` while recoloring `places/` folder icons to harmonize with the wallpaper.
  - **Terminals**: **Ghostty** (`~/.config/ghostty/themes/pigmint` + marker-bounded `config.ghostty`/`config` auto-wiring + live `SIGUSR2` reload across standard & Flatpak installs), **GNOME Terminal** (`dconf` profile color theming without renaming your existing profile), optional opt-in PTY OSC broadcast (`osc_broadcast = true` in `config.toml`), plus Kitty, Alacritty, Tilix, and WezTerm configs.
  - **Xed Text Editor**: Generates GtkSourceView `pigmint.xml` and sets `org.x.editor.preferences.editor scheme`.
  - **Browsers**:
    - **Helium / Chromium / Chrome / Brave / Edge**: Managed policy JSON (`BrowserThemeColor` + `BrowserColorScheme`), unpacked theme extension (`~/.local/share/pigmint/chromium-theme`), and atomic user-space `Preferences` (`user_color2` / `color_variant2` / `color_scheme2`) across `net.imput.helium`, Flatpak Helium, `chromium`, `google-chrome`, and `BraveSoftware` (skipped safely while browser lock is alive).
    - **Firefox**: Marker-bounded `user.js`, `pigmint-chrome.css`, `pigmint-content.css` across standard & Flatpak profiles.
  - **Apps & Custom Templates**: VS Code / VSCodium (`_watch: true` extension with comment-preserving JSONC updates that never overwrite malformed `settings.json`), `btop`, `qt5ct`/`qt6ct`, Neovim, custom `~/.config/pigmint/templates/*.tpl` (`# pigmint-output: <path>`), and `~/.config/pigmint/hooks.d/*` (executed after all targets finish).
- **Automatic Wallpaper Watcher** (`pigmint watch`): Singleton-locked `gsettings monitor` daemon that ignores non-image URIs (e.g. XML slideshows), reloads `config.toml` live, respects manual CLI/GUI applies, and never re-applies after `pigmint reset`.
- **Native GTK3 Studio GUI** (`pigmint gui` / `pigmint-gui`).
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

# Apply wallpaper & generate full Mint theme
pigmint apply /path/to/wallpaper.jpg --extract vibrant --tint 0.45

# Keep current wallpaper, apply theme only
pigmint apply /path/to/wallpaper.jpg --no-wallpaper

# Launch GTK3 studio GUI
pigmint gui

# Watch Mint wallpaper changes continuously
pigmint watch

# Restore original Linux Mint defaults
pigmint reset
```

## Isolated Testing in Linux Mint 22.3 Docker Container

Run all host unit tests (isolated in `tmp_path`, zero host modifications):

```bash
pytest -v tests/test_oklab.py tests/test_palette.py tests/test_templates.py tests/test_targets_unit.py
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
