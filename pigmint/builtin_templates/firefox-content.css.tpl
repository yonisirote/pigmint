/* Pigmint dynamic Firefox internal pages stylesheet ({{ mode }}) */
@-moz-document url("about:newtab"), url("about:home"), url("about:blank"), url-prefix("about:") {
  :root,
  body {
    --newtab-background-color: {{ background }} !important;
    --newtab-background-color-secondary: {{ card_bg }} !important;
    --newtab-text-primary-color: {{ foreground }} !important;
    --newtab-text-secondary-color: {{ dark_foreground }} !important;
    --newtab-primary-action-background: {{ accent }} !important;
    --newtab-primary-action-background-hover: {{ accent_hover }} !important;
    background-color: {{ background }} !important;
    color: {{ foreground }} !important;
  }

  .search-wrapper .search-handoff-button,
  .top-site-outer .tile {
    background-color: {{ card_bg }} !important;
    color: {{ foreground }} !important;
    border-color: {{ border }} !important;
  }

  a {
    color: {{ accent }} !important;
  }
}
