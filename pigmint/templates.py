"""Omarchy-inspired template engine supporting perceptual OKLab modifiers and user overrides."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional

from pigmint.oklab import (
    adjust_lightness,
    format_rgb_csv,
    hex_to_rgb,
    mix_oklab,
    rgb_to_hex,
)
from pigmint.palette import Palette

_BUILTIN_DIR = Path(__file__).resolve().parent / "builtin_templates"
_TOKEN_RE = re.compile(r"\{\{\s*([^}]+?)\s*\}\}")
_CUSTOM_OUTPUT_RE = re.compile(r"^\s*(?:#|//|/\*)\s*pigmint-output:\s*(.+?)(?:\s*\*/)?\s*$")


@dataclass
class CustomTemplate:
    """User custom template discovered under ~/.config/pigmint/templates/."""

    name: str
    template_path: Path
    output_path: Path


def _resolve_color_arg(token: str, palette_dict: Dict[str, object]) -> str:
    if token in palette_dict and isinstance(palette_dict[token], str):
        val = str(palette_dict[token])
        if val.startswith("#"):
            return val
    if token.startswith("#") and len(token) in (4, 7, 9):
        return rgb_to_hex(hex_to_rgb(token))
    raise KeyError(f"Unknown color reference in template: {token!r}")


def _format_variant(hex_color: str, fmt: str) -> str:
    clean = rgb_to_hex(hex_to_rgb(hex_color))
    if fmt == "strip":
        return clean.lstrip("#")
    if fmt == "rgb":
        return format_rgb_csv(hex_to_rgb(clean))
    return clean


def _evaluate_expression(expr: str, palette_dict: Dict[str, object]) -> str:
    parts = expr.strip().split()
    if not parts:
        return ""

    head = parts[0]

    # Function forms: mix, mix_strip, mix_rgb, lighten, darken
    if head in ("mix", "mix_strip", "mix_rgb") and len(parts) == 4:
        c1 = _resolve_color_arg(parts[1], palette_dict)
        c2 = _resolve_color_arg(parts[2], palette_dict)
        ratio = float(parts[3])
        mixed = mix_oklab(c1, c2, ratio)
        fmt = head.split("_", 1)[1] if "_" in head else "hex"
        return _format_variant(mixed, fmt)

    if head in ("lighten", "darken") and len(parts) == 3:
        c1 = _resolve_color_arg(parts[1], palette_dict)
        amount = float(parts[2])
        delta = amount if head == "lighten" else -amount
        return adjust_lightness(c1, delta)

    # Alpha modifier: {{ key_rgba 0.85 }}
    if head.endswith("_rgba") and len(parts) == 2:
        key = head[:-5]
        alpha = max(0.0, min(1.0, float(parts[1])))
        c = _resolve_color_arg(key, palette_dict)
        r, g, b = hex_to_rgb(c)
        return f"rgba({r}, {g}, {b}, {alpha:g})"

    # Single-token lookups & suffix modifiers
    if len(parts) == 1:
        if head in palette_dict:
            return str(palette_dict[head])
        if head.endswith("_toml"):
            key = head[:-5]
            if key in palette_dict:
                return json.dumps(str(palette_dict[key]))
        if head.endswith("_strip"):
            key = head[:-6]
            return _format_variant(_resolve_color_arg(key, palette_dict), "strip")
        if head.endswith("_rgb"):
            key = head[:-4]
            return _format_variant(_resolve_color_arg(key, palette_dict), "rgb")

    raise KeyError(f"Unsupported template expression: {{{{ {expr} }}}}")


def render_template_string(
    template_text: str,
    palette: Palette,
    template_name: Optional[str] = None,
) -> str:
    """Render a template string against a Palette."""
    pdata = palette.to_dict()
    source_label = template_name or "<inline template>"

    def _replace(match: re.Match[str]) -> str:
        expr = match.group(1)
        try:
            return _evaluate_expression(expr, pdata)
        except (KeyError, ValueError, TypeError, IndexError) as exc:
            raise ValueError(
                f"Failed to render {source_label} expression '{{{{ {expr} }}}}': {exc}"
            ) from exc

    return _TOKEN_RE.sub(_replace, template_text)


def load_template_text(
    template_name: str,
    user_templates_dir: Optional[Path] = None,
) -> str:
    """Load template text, preferring user overrides in ~/.config/pigmint/templates/."""
    if user_templates_dir is not None:
        override = user_templates_dir / template_name
        if override.is_file():
            return override.read_text(encoding="utf-8")

    builtin_path = _BUILTIN_DIR / template_name
    if not builtin_path.is_file():
        raise FileNotFoundError(f"Template not found: {template_name}")
    return builtin_path.read_text(encoding="utf-8")


def render_named_template(
    template_name: str,
    palette: Palette,
    user_templates_dir: Optional[Path] = None,
) -> str:
    """Load and render a named template (with optional user override)."""
    raw = load_template_text(template_name, user_templates_dir=user_templates_dir)
    return render_template_string(raw, palette, template_name=template_name)


def discover_custom_templates(user_templates_dir: Path) -> List[CustomTemplate]:
    """Find user-defined .tpl files containing a `# pigmint-output: <path>` header."""
    if not user_templates_dir.is_dir():
        return []

    found: List[CustomTemplate] = []
    for path in sorted(user_templates_dir.glob("*.tpl")):
        if not path.is_file():
            continue
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()[:5]
        for line in lines:
            match = _CUSTOM_OUTPUT_RE.match(line)
            if match:
                raw_out = os.path.expandvars(match.group(1).strip())
                if not raw_out:
                    break
                out_path = Path(raw_out).expanduser()
                # Reject parent-directory traversal in user-supplied output directives.
                if ".." in Path(raw_out).parts or ".." in out_path.parts:
                    break
                found.append(CustomTemplate(name=path.name, template_path=path, output_path=out_path))
                break
    return found


def render_custom_template(template_path: Path, palette: Palette) -> str:
    """Render a custom user template while stripping its `# pigmint-output:` directive line."""
    lines = template_path.read_text(encoding="utf-8").splitlines(keepends=True)
    cleaned: List[str] = []
    stripped_once = False
    for idx, line in enumerate(lines):
        if not stripped_once and idx < 5 and _CUSTOM_OUTPUT_RE.match(line):
            stripped_once = True
            continue
        cleaned.append(line)
    return render_template_string("".join(cleaned), palette, template_name=template_path.name)
