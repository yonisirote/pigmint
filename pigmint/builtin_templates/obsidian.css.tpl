/* Pigmint Obsidian CSS snippet ({{ mode }}) */
.theme-{{ mode }},
body {
  --background-primary: {{ background }};
  --background-primary-alt: {{ darker_background }};
  --background-secondary: {{ sidebar_bg }};
  --background-secondary-alt: {{ panel_bg }};
  --background-modifier-hover: {{ card_bg }};
  --background-modifier-active-hover: {{ selection }};
  --background-modifier-border: {{ border }};
  --titlebar-background: {{ header_bg }};
  --titlebar-background-focused: {{ header_bg }};
  --text-normal: {{ foreground }};
  --text-muted: {{ dark_foreground }};
  --text-faint: {{ muted }};
  --text-on-accent: {{ on_accent }};
  --interactive-accent: {{ accent }};
  --interactive-accent-hover: {{ accent_hover }};
  --text-accent: {{ accent }};
  --text-accent-hover: {{ accent_hover }};
  --nav-item-color-active: {{ foreground }};
  --tag-color: {{ secondary }};
  --text-selection: {{ selection }};
}
