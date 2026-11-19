# Changelog

## Unreleased

### Added

- Query mode (Wave 1): `rhumb <path> --query "what leads to /checkout?"` plus
  `--intent`, `--target`, `--scope {default,from,all_entries}`, `--from`,
  `--top-k`, `--max-depth`, `--max-paths`, `--max-paths-total`, `--max-entries`,
  `--format {json,text}`, and `--fail-on-empty`.
- `query_funnel()` and `query_codebase()` return the universal query envelope
  (`schema_version: "1"`) with per-hop evidence, capability reporting, and typed
  `unresolved` absence reasons. `query/` never prints and never imports the CLI.
- Shipped contract at `src/rhumb/query/schema/query-envelope.v1.json`, with
  vocabularies and the authoritative deviation log in the adjacent `README.md`.
- Wave 0 regression armour: `--journey` goldens for React Router, TanStack, and
  Expo (`tests/golden/journey/`), monorepo detection tests, and baseline
  timings in `docs/wave-0-baseline.md`.
- `rhumb.journeys.paths`: `GraphIndex`, `adjacency_with_evidence()`, and
  `enumerate_paths()` returning `clipped` / `depth_limited` cap flags.
- `funnels[*].edges[].shared_chrome` marks a hop that came from a global-nav edge
  (`from_path is None`) attributed to the entry route, so "this page links to X"
  is never claimed when a shared component actually does.

### Changed

- `print_prerequisites()` writes to stderr. It is exported from `rhumb`, so this
  is API-visible: code that captured its stdout must read stderr instead. The
  motivation is that `--journey -v` was leaking diagnostics into stdout.
- CLI output streams are re-encoded to UTF-8 when they are non-UTF-8 pipes,
  fixing a crash on non-ASCII route text under Windows cp1252.

### Fixed

- `rhumb <path> --journey -v` emits pure JSON on stdout again, matching the
  documented pipe-safe contract.
- Directory traversal prunes `node_modules`, `dist`, `build`, `.git`, and the
  plugin-specific dirs (`.tanstack`, `.expo`) instead of walking them and
  filtering afterwards. On a 447-file TanStack dashboard this took the full
  `--journey` run from **44.6 s to 0.42 s**; output is unchanged (goldens pass).
- Query target extraction keeps `$param` segments, so
  `/project/$projectId/home` no longer collapses to `/project`.

### Notes

- Wave 1 does not extract analytics events, embed text, or call an LLM.
  Non-funnel intents (`locate`, `architecture`, `impact`, `runtime`) return an
  envelope that reports the missing capability instead of guessing.
- Query caps and `--top-k` are per project; `paths_available` reports the count
  before `--top-k` so results are never silently omitted.

## 0.1.0 — 2026-07-15

First public release (alpha).

- Journey extract for React Router, TanStack Router, Expo Router
- CLI: `rhumb <path> --journey` (ends + gaps JSON)
- Library API: `extract_end_routes`, `extract_journeys`, `analyze`
- Vue Router / SvelteKit stubs registered; other frameworks detected only
