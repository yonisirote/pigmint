{
  "name": "Pigmint",
  "type": "{{ mode }}",
  "colors": {
    "focusBorder": "{{ accent }}",
    "foreground": "{{ foreground }}",
    "selection.background": "{{ selection }}",
    "editor.background": "{{ background }}",
    "editor.foreground": "{{ foreground }}",
    "editorCursor.foreground": "{{ cursor }}",
    "editor.lineHighlightBackground": "{{ card_bg }}",
    "editor.selectionBackground": "{{ selection }}",
    "editorLineNumber.foreground": "{{ muted }}",
    "editorLineNumber.activeForeground": "{{ accent }}",
    "activityBar.background": "{{ panel_bg }}",
    "activityBar.foreground": "{{ foreground }}",
    "activityBar.border": "{{ border }}",
    "activityBarBadge.background": "{{ accent }}",
    "activityBarBadge.foreground": "{{ on_accent }}",
    "sideBar.background": "{{ sidebar_bg }}",
    "sideBar.foreground": "{{ foreground }}",
    "sideBar.border": "{{ border }}",
    "sideBarSectionHeader.background": "{{ header_bg }}",
    "panel.background": "{{ panel_bg }}",
    "panel.border": "{{ border }}",
    "statusBar.background": "{{ panel_bg }}",
    "statusBar.foreground": "{{ foreground }}",
    "statusBar.border": "{{ border }}",
    "titleBar.activeBackground": "{{ header_bg }}",
    "titleBar.activeForeground": "{{ foreground }}",
    "titleBar.inactiveBackground": "{{ panel_bg }}",
    "titleBar.inactiveForeground": "{{ dark_foreground }}",
    "editorGroupHeader.tabsBackground": "{{ dark_background }}",
    "tab.activeBackground": "{{ background }}",
    "tab.activeForeground": "{{ foreground }}",
    "tab.activeBorderTop": "{{ accent }}",
    "tab.inactiveBackground": "{{ dark_background }}",
    "tab.inactiveForeground": "{{ dark_foreground }}",
    "button.background": "{{ accent }}",
    "button.foreground": "{{ on_accent }}",
    "button.hoverBackground": "{{ accent_hover }}",
    "badge.background": "{{ accent }}",
    "badge.foreground": "{{ on_accent }}",
    "dropdown.background": "{{ card_bg }}",
    "dropdown.foreground": "{{ foreground }}",
    "dropdown.border": "{{ border }}",
    "input.background": "{{ view_bg }}",
    "input.foreground": "{{ foreground }}",
    "input.border": "{{ border }}",
    "list.activeSelectionBackground": "{{ accent }}",
    "list.activeSelectionForeground": "{{ on_accent }}",
    "list.inactiveSelectionBackground": "{{ selection }}",
    "list.hoverBackground": "{{ card_bg }}",
    "terminal.background": "{{ background }}",
    "terminal.foreground": "{{ foreground }}",
    "terminal.ansiBlack": "{{ color0 }}",
    "terminal.ansiRed": "{{ color1 }}",
    "terminal.ansiGreen": "{{ color2 }}",
    "terminal.ansiYellow": "{{ color3 }}",
    "terminal.ansiBlue": "{{ color4 }}",
    "terminal.ansiMagenta": "{{ color5 }}",
    "terminal.ansiCyan": "{{ color6 }}",
    "terminal.ansiWhite": "{{ color7 }}",
    "terminal.ansiBrightBlack": "{{ color8 }}",
    "terminal.ansiBrightRed": "{{ color9 }}",
    "terminal.ansiBrightGreen": "{{ color10 }}",
    "terminal.ansiBrightYellow": "{{ color11 }}",
    "terminal.ansiBrightBlue": "{{ color12 }}",
    "terminal.ansiBrightMagenta": "{{ color13 }}",
    "terminal.ansiBrightCyan": "{{ color14 }}",
    "terminal.ansiBrightWhite": "{{ color15 }}"
  },
  "tokenColors": [
    {
      "scope": ["comment", "punctuation.definition.comment"],
      "settings": { "foreground": "{{ muted }}", "fontStyle": "italic" }
    },
    {
      "scope": ["string", "constant.other.symbol"],
      "settings": { "foreground": "{{ green }}" }
    },
    {
      "scope": ["constant.numeric", "constant.language"],
      "settings": { "foreground": "{{ orange }}" }
    },
    {
      "scope": ["keyword", "storage.type", "storage.modifier"],
      "settings": { "foreground": "{{ magenta }}" }
    },
    {
      "scope": ["entity.name.function", "support.function"],
      "settings": { "foreground": "{{ blue }}" }
    },
    {
      "scope": ["entity.name.type", "entity.name.class"],
      "settings": { "foreground": "{{ yellow }}" }
    },
    {
      "scope": ["variable", "meta.definition.variable"],
      "settings": { "foreground": "{{ foreground }}" }
    }
  ]
}
