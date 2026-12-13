`@nexus-agent-framework/ui` **1.1.0** expands the shared React component kit with five accessible,
strict-CSP, token-themed components (zero inline styles, zero axe-core violations).

```bash
npm install @nexus-agent-framework/tokens@^1.0.1 @nexus-agent-framework/ui@^1.1.0
```

## What's new in 1.1.0

* **`Breadcrumb`**: accessible `<nav aria-label="Breadcrumb">` trail with `aria-current="page"` on
  the active crumb and link/button support.
* **`Pagination`**: Previous/Next controls, automatic ellipsis compression for long page ranges,
  and `aria-current="page"` semantics.
* **`DatePicker`**: native accessible `<input type="date">` following the Field contract (explicit
  label, hint, error, `aria-invalid`) with optional quick-select preset buttons.
* **`CommandPalette`**: keyboard-first modal command launcher (`ArrowUp`/`ArrowDown`/`Enter`/`Esc`,
  optional `Cmd+K`/`Ctrl+K` binding, live filtering, groups, and `<kbd>` shortcuts).
* **`BarChart`**: pure-SVG responsive vertical bar chart styled via CSS classes with an optional
  target line and screen-reader data table.

## Release tarballs (`releases/`)

* `releases/nexus-agent-framework-tokens-1.0.1.tgz` (unchanged)
* `releases/nexus-agent-framework-ui-1.1.0.tgz`
