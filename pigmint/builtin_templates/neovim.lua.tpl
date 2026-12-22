-- Pigmint generated Neovim colorscheme snippet ({{ mode }})
local c = {
  bg = "{{ background }}",
  bg_alt = "{{ lighter_background }}",
  fg = "{{ foreground }}",
  muted = "{{ dark_foreground }}",
  accent = "{{ accent }}",
  secondary = "{{ secondary }}",
  red = "{{ red }}",
  green = "{{ green }}",
  yellow = "{{ yellow }}",
  blue = "{{ blue }}",
  magenta = "{{ magenta }}",
  cyan = "{{ cyan }}",
  orange = "{{ orange }}",
}

vim.o.background = "{{ mode }}"
vim.cmd("highlight clear")
if vim.fn.exists("syntax_on") == 1 then
  vim.cmd("syntax reset")
end
vim.g.colors_name = "pigmint"
vim.api.nvim_set_hl(0, "Normal", { fg = c.fg, bg = c.bg })
vim.api.nvim_set_hl(0, "CursorLine", { bg = c.bg_alt })
vim.api.nvim_set_hl(0, "LineNr", { fg = c.muted })
vim.api.nvim_set_hl(0, "CursorLineNr", { fg = c.accent, bold = true })
vim.api.nvim_set_hl(0, "Visual", { bg = "{{ selection }}" })
vim.api.nvim_set_hl(0, "Comment", { fg = c.muted, italic = true })
vim.api.nvim_set_hl(0, "String", { fg = c.green })
vim.api.nvim_set_hl(0, "Keyword", { fg = c.magenta, bold = true })
vim.api.nvim_set_hl(0, "Function", { fg = c.blue })
vim.api.nvim_set_hl(0, "Type", { fg = c.yellow })
vim.api.nvim_set_hl(0, "Constant", { fg = c.orange })
vim.api.nvim_set_hl(0, "DiagnosticError", { fg = c.red })
vim.api.nvim_set_hl(0, "DiagnosticWarn", { fg = c.yellow })
vim.api.nvim_set_hl(0, "DiagnosticInfo", { fg = c.cyan })
