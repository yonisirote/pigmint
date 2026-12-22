/* Pigmint dynamic Firefox chrome stylesheet ({{ mode }}) */
:root {
  --pigmint-bg: {{ background }};
  --pigmint-panel: {{ panel_bg }};
  --pigmint-header: {{ header_bg }};
  --pigmint-card: {{ card_bg }};
  --pigmint-fg: {{ foreground }};
  --pigmint-muted: {{ dark_foreground }};
  --pigmint-accent: {{ accent }};
  --pigmint-on-accent: {{ on_accent }};
  --pigmint-border: {{ border }};
  --lwt-text-color: var(--pigmint-fg);
  --toolbar-color: var(--pigmint-fg);
}

#navigator-toolbox,
#TabsToolbar,
#nav-bar,
#PersonalToolbar {
  background-color: var(--pigmint-header) !important;
  color: var(--pigmint-fg) !important;
  border-color: var(--pigmint-border) !important;
}

.tabbrowser-tab {
  color: var(--pigmint-fg) !important;
}

.tabbrowser-tab .tab-label {
  color: var(--pigmint-fg) !important;
}

.tabbrowser-tab[selected="true"] .tab-background {
  background-color: var(--pigmint-card) !important;
  outline: 1px solid var(--pigmint-accent) !important;
}

.tabbrowser-tab:hover:not([selected="true"]) .tab-background {
  background-color: {{ mix header_bg accent 0.14 }} !important;
}

#urlbar-background,
#searchbar {
  background-color: var(--pigmint-panel) !important;
  background-image: none !important;
  color: var(--pigmint-fg) !important;
  border: 1px solid var(--pigmint-border) !important;
}

#urlbar[focused="true"] > #urlbar-background {
  border-color: var(--pigmint-accent) !important;
}

.urlbarView {
  background-color: var(--pigmint-panel) !important;
  color: var(--pigmint-fg) !important;
}

.urlbarView-row[selected] {
  background-color: var(--pigmint-accent) !important;
  color: var(--pigmint-on-accent) !important;
}

menupopup,
panel {
  --panel-background: var(--pigmint-panel) !important;
  --panel-color: var(--pigmint-fg) !important;
  --panel-border-color: var(--pigmint-border) !important;
}

::selection {
  background-color: var(--pigmint-accent) !important;
  color: var(--pigmint-on-accent) !important;
}
