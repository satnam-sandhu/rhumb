# Changelog

## Unreleased

### Added

- Event graph (Wave 2): `rhumb <path> --event payment_completed` answers "what
  leads to this event?" from static source. Detectors for PostHog, Segment, and
  Firebase, plus repeatable `--event-call CALLEE` for custom wrappers.
- `src/rhumb/events.py`: `extract_events()` (PostHog/Segment/Firebase/custom
  detection, import bindings, static name ladder, dedupe, coverage counters) and
  `link_events()` (page file / layout / component stem, all candidates returned).
- Event results in the universal envelope: `kind: "event"` with `call_sites[]`,
  `links[]` (route + method + confidence), `linked_routes[]`, and the same
  `pathObject` funnels a route uses. `answer.subject` is now a route-or-event
  union; a route subject is byte-identical to Wave 1.
- `query_funnel(path, route=None, *, event=...)` and
  `query_codebase(..., event=..., event_calls=...)`.
- `journeys/route_files.py`: one owner for file ↔ route mapping, including
  `page_file_for_route()` (never returns a file that does not exist, never
  treats a route config module as a page).
- `journeys/parse_js.py`: `extract_import_bindings()`, `resolve_relative_module()`,
  public `find_local_initializer()`, `same_file_string_constants()`,
  `object_literal_properties()`, `find_export_specifier_source()`, and
  `follow_export(..., imported_name=...)` so aliased imports resolve.
- `framework.project_root_for_file()` implements the deepest-root assignment used
  by event scanning.
- `query/text.py`: one normalization function for token matching, reused by Wave 3.
- `examples/events-shop/`: runnable demo app (no `npm install`) with the expected
  answers documented.
- `docs/wave-2-baseline.md`: measured event-scan cost per fixture.
- Tests: `tests/test_events.py`, `tests/test_event_linking.py`,
  `tests/test_query_event.py`, and `tests/test_query_contract_drift.py`.

### Changed

- `--query`/`--target` with no route token now treats the text as an event
  target and returns an envelope (`event_not_found` or
  `event_not_found_incomplete`) instead of exiting 1. `--fail-on-empty` still
  exits 3 when nothing matched.
- Route answers change in exactly three JSON paths: `results[].data.page_file`
  is populated when derivation is provable, and
  `capabilities[event_graph].status`/`.reason` report `skipped` /
  "no event target in this query" instead of `unavailable`. The drift test
  enforces this allowlist.
- `parse_js` no longer raises on non-UTF-8 source; the file is reported as a
  parse failure instead of aborting a scan.

### Added (Wave 1)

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
