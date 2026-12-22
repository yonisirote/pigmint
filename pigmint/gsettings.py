"""Safe, testable wrappers around `gsettings` and `dconf`."""

from __future__ import annotations

import shutil
import subprocess
from typing import Any, Dict, List, Optional, Protocol, Set, Tuple


class SettingsBackend(Protocol):
    """Protocol implemented by GSettingsClient and FakeGSettingsClient."""

    def has_schema(self, schema: str) -> bool: ...
    def get(self, schema: str, key: str) -> Optional[str]: ...
    def set(self, schema: str, key: str, value: str) -> bool: ...
    def dconf_read(self, path: str) -> Optional[str]: ...
    def dconf_write(self, path: str, value: str) -> bool: ...
    def dconf_load(self, path_prefix: str, content: str) -> bool: ...
    def dconf_reset(self, path: str) -> bool: ...


class GSettingsClient:
    """In-process Gio.Settings client with subprocess fallback to `gsettings` and `dconf`."""

    def __init__(self) -> None:
        self._schemas_cache: Optional[Set[str]] = None
        self._schemas: Dict[str, Optional[Any]] = {}
        self._settings: Dict[str, Any] = {}
        self._gio_loaded = False
        self._gio: Any = None
        self._glib: Any = None
        self._schema_source: Any = None
        self._gsettings_bin = shutil.which("gsettings")
        self._dconf_bin = shutil.which("dconf")

    def _ensure_gio(self) -> bool:
        if self._gio_loaded:
            return self._gio is not None and self._schema_source is not None
        self._gio_loaded = True
        try:
            import gi

            try:
                gi.require_version("Gio", "2.0")
            except ValueError:
                pass
            from gi.repository import Gio, GLib

            self._gio = Gio
            self._glib = GLib
            self._schema_source = Gio.SettingsSchemaSource.get_default()
        except Exception:
            self._gio = None
            self._glib = None
            self._schema_source = None
        return self._gio is not None and self._schema_source is not None

    def _lookup_schema(self, schema: str) -> Optional[Any]:
        if not self._ensure_gio():
            return None
        if schema in self._schemas:
            return self._schemas[schema]
        try:
            schema_obj = self._schema_source.lookup(schema, True)
        except Exception:
            schema_obj = None
        self._schemas[schema] = schema_obj
        return schema_obj

    def _get_gio_settings(self, schema: str) -> Any:
        settings = self._settings.get(schema)
        if settings is None:
            settings = self._gio.Settings.new(schema)
            self._settings[schema] = settings
        return settings

    def _run(self, args: List[str], input_text: Optional[str] = None) -> Tuple[int, str, str]:
        try:
            proc = subprocess.run(
                args,
                input=input_text,
                capture_output=True,
                text=True,
                timeout=8,
                check=False,
            )
            return proc.returncode, proc.stdout.strip(), proc.stderr.strip()
        except (OSError, subprocess.SubprocessError) as exc:
            return 1, "", str(exc)

    def has_schema(self, schema: str) -> bool:
        if self._lookup_schema(schema) is not None:
            return True
        if not self._gsettings_bin:
            return False
        if self._schemas_cache is None:
            rc, out, _ = self._run([self._gsettings_bin, "list-schemas"])
            if rc == 0:
                self._schemas_cache = set(out.splitlines())
            else:
                self._schemas_cache = set()
        return schema in self._schemas_cache

    def get(self, schema: str, key: str) -> Optional[str]:
        schema_obj = self._lookup_schema(schema)
        if schema_obj is not None:
            try:
                if schema_obj.has_key(key):
                    settings = self._get_gio_settings(schema)
                    variant = settings.get_value(key)
                    if variant.get_type_string() == "s":
                        return variant.get_string()
                    return variant.print_(False)
            except Exception:
                pass
        if not self.has_schema(schema) or not self._gsettings_bin:
            return None
        rc, out, _ = self._run([self._gsettings_bin, "get", schema, key])
        if rc != 0:
            return None
        return _strip_gsettings_quotes(out)

    def set(self, schema: str, key: str, value: str) -> bool:
        schema_obj = self._lookup_schema(schema)
        if schema_obj is not None:
            try:
                if schema_obj.has_key(key):
                    settings = self._get_gio_settings(schema)
                    expected_type = schema_obj.get_key(key).get_value_type()
                    if expected_type.dup_string() == "s":
                        ok = bool(settings.set_string(key, value))
                    else:
                        variant = self._glib.Variant.parse(expected_type, value, None, None)
                        ok = bool(settings.set_value(key, variant))
                    if ok:
                        self._gio.Settings.sync()
                    return ok
            except Exception:
                pass
        if not self.has_schema(schema) or not self._gsettings_bin:
            return False
        rc, _, _ = self._run([self._gsettings_bin, "set", schema, key, value])
        return rc == 0

    def dconf_read(self, path: str) -> Optional[str]:
        if not self._dconf_bin:
            return None
        rc, out, _ = self._run([self._dconf_bin, "read", path])
        if rc != 0 or out == "":
            return None
        return out

    def dconf_write(self, path: str, value: str) -> bool:
        if not self._dconf_bin:
            return False
        rc, _, _ = self._run([self._dconf_bin, "write", path, value])
        return rc == 0

    def dconf_load(self, path_prefix: str, content: str) -> bool:
        if not self._dconf_bin:
            return False
        rc, _, _ = self._run([self._dconf_bin, "load", path_prefix], input_text=content)
        return rc == 0

    def dconf_reset(self, path: str) -> bool:
        if not self._dconf_bin:
            return False
        rc, _, _ = self._run([self._dconf_bin, "reset", "-f", path])
        return rc == 0


def _strip_gsettings_quotes(val: str) -> str:
    if len(val) >= 2 and val.startswith("'") and val.endswith("'"):
        inner = val[1:-1]
        return inner.replace("\\'", "'").replace("\\\\", "\\")
    return val


class FakeGSettingsClient:
    """In-memory mock GSettings/dconf backend for isolated unit tests."""

    def __init__(
        self,
        schemas: Optional[Set[str]] = None,
        initial: Optional[Dict[Tuple[str, str], str]] = None,
        dconf_initial: Optional[Dict[str, str]] = None,
    ) -> None:
        self.schemas: Set[str] = set(
            schemas
            if schemas is not None
            else {
                "org.cinnamon.desktop.background",
                "org.cinnamon.theme",
                "org.cinnamon.desktop.interface",
                "org.cinnamon.desktop.wm.preferences",
                "org.gnome.desktop.interface",
                "org.x.apps.portal",
                "org.x.editor.preferences.editor",
                "org.gnome.Terminal.ProfilesList",
            }
        )
        self.values: Dict[Tuple[str, str], str] = {
            ("org.cinnamon.desktop.background", "picture-uri"): "file:///usr/share/backgrounds/linuxmint/default_background.jpg",
            ("org.cinnamon.desktop.background", "picture-options"): "zoom",
            ("org.cinnamon.theme", "name"): "Mint-Y-Dark",
            ("org.cinnamon.desktop.interface", "gtk-theme"): "Mint-Y-Dark",
            ("org.cinnamon.desktop.interface", "icon-theme"): "Mint-Y",
            ("org.cinnamon.desktop.wm.preferences", "theme"): "Mint-Y-Dark",
            ("org.gnome.desktop.interface", "gtk-theme"): "Mint-Y-Dark",
            ("org.gnome.desktop.interface", "icon-theme"): "Mint-Y",
            ("org.gnome.desktop.interface", "color-scheme"): "prefer-dark",
            ("org.x.apps.portal", "color-scheme"): "prefer-dark",
            ("org.x.editor.preferences.editor", "scheme"): "oblivion",
        }
        if initial:
            self.values.update(initial)
        self.dconf: Dict[str, str] = dict(dconf_initial or {})

    def has_schema(self, schema: str) -> bool:
        return schema in self.schemas

    def get(self, schema: str, key: str) -> Optional[str]:
        if not self.has_schema(schema):
            return None
        return _strip_gsettings_quotes(self.values.get((schema, key), ""))

    def set(self, schema: str, key: str, value: str) -> bool:
        if not self.has_schema(schema):
            return False
        self.values[(schema, key)] = _strip_gsettings_quotes(value)
        return True

    def dconf_read(self, path: str) -> Optional[str]:
        return self.dconf.get(path)

    def dconf_write(self, path: str, value: str) -> bool:
        self.dconf[path] = value
        return True

    def dconf_load(self, path_prefix: str, content: str) -> bool:
        base = path_prefix if path_prefix.endswith("/") else f"{path_prefix}/"
        section_prefix = base
        for raw_line in content.splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("[") and line.endswith("]"):
                sec = line[1:-1].strip().strip("/")
                section_prefix = base if not sec else f"{base}{sec}/"
                continue
            if "=" not in line:
                continue
            key, value = line.split("=", 1)
            self.dconf[f"{section_prefix}{key.strip()}"] = value.strip()
        return True

    def dconf_reset(self, path: str) -> bool:
        removed = False
        for k in list(self.dconf.keys()):
            if k == path or (path.endswith("/") and k.startswith(path)):
                del self.dconf[k]
                removed = True
        return removed or True
