# Pigmint

## Safety

- Pigmint changes real Linux Mint Cinnamon settings, user configuration, browser policies, and wallpapers. Do not use `pigmint apply`, `pigmint reset`, or `pigmint watch` as routine validation on the host.
- Do not run `install.sh` or `uninstall.sh` merely to test code changes. The installer modifies user files and can install a privileged browser-policy helper; it must run as a normal user, not with sudo.
- Preserve test isolation. Host tests use temporary directories and fake GSettings so they do not touch the real desktop.

## Setup and checks

- Python dependencies and dev extras are declared in `pyproject.toml`; Python 3.10 or newer is required.
- If a virtual environment is needed:

  ```bash
  python3 -m venv .venv
  .venv/bin/python -m pip install -e '.[dev]'
  ```

- Run the host-safe unit suite:

  ```bash
  .venv/bin/python -m pytest -v tests/test_oklab.py tests/test_palette.py tests/test_templates.py tests/test_targets_unit.py tests/test_reliability.py
  ```

- `./docker/run-e2e.sh` is the full Linux Mint 22.3 Cinnamon integration test. It builds a Docker image and writes `docker/screenshots/`; use it for container/desktop integration changes, not as the default quick check.
- Do not set `PIGMINT_DOCKER_E2E=1` and run `tests/test_mint_e2e.py` on the host. That test expects the isolated Mint container and exercises real desktop state.

## Source map

- `pigmint/oklab.py` and `pigmint/palette.py`: color conversion and palette extraction.
- `pigmint/engine.py`: apply/reset orchestration.
- `pigmint/targets/`: application-specific side effects.
- `pigmint/templates.py` and `pigmint/builtin_templates/`: template rendering and built-in target templates.
- `pigmint/gsettings.py` and `pigmint/state.py`: settings abstraction, paths, and saved state.
- `pigmint/gui.py`: GTK3 Theme Studio; use targeted symbol searches in this large file rather than reading it end to end.
- `tests/conftest.py`: temporary-home, fake-settings, and synthetic-theme fixtures. Reuse these for new host-side tests.
