# Changelog

## Unreleased

## 0.2.1 — 2026-12-28

### Added

- TanStack Router dynamic target resolution: route constants and tables,
  computed lookups, finite helper returns, template paths, and tsconfig/jsconfig
  path aliases. Route-owned and layout-guard redirects are expanded to their
  affected routes; ambiguous or runtime targets remain explicit gaps.

## 0.2.0 — 2026-12-24

### Added

- Agent bundle mode (`rhumb.agent.v1`): `rhumb <repo> --agent-bundle <dir>`
  atomically writes `manifest.json`, `routes.jsonl`, `journeys.jsonl`,
  `mappings.jsonl`, `chunks.jsonl`, and `embeddings.jsonl`, prints the manifest
  on success, and exits non-zero without touching a previous output on failure.
  Includes route metadata, journey step provenance, event captures,
  feature-flag calls (PostHog, LaunchDarkly, Unleash, Statsig, OpenFeature),
  handler candidates, token-bounded line chunks (`rhumb.token_window.v1`), and
  required local pinned-model embeddings (256-d, no provider/credential flags).
  Added `src/rhumb/bundle/`, `flags.py`, `handlers.py`,
  `docs/agent-bundle.md`, and `docs/agent-bundle-findings.md`;
  `--agent-bundle`, `--max-files`, `--max-chunks` CLI flags. The
  `--journey` output is unchanged.
- OSS audit hardening: symlinks escaping the scan root are skipped;
  duplicate route IDs collapse deterministically with warnings/gaps; default
  exports resolve component symbols correctly; oversized lines are emitted as
  flagged single-line chunks; generated dirs are excluded; unregistered
  frameworks emit warnings. Tested against `cal.com`, `formbricks`, `novu`,
  `documenso`, `supabase`, and local apps.
- Semantic locate and natural-language target resolution (Wave 3):
  `rhumb <path> --query "where is auth handled?"` returns ranked `route`,
  `event`, `file`, `gap`, and `framework` results, and
  `--query "my activation event is user paying"` resolves a funnel target
  without an LLM. Hybrid scoring is char n-gram TF-IDF plus pinned `model2vec`
  vectors (installed and enabled by default), fused with RRF behind a per-kind
  absolute relevance gate.
- `src/rhumb/query/`: `corpus.py`, `documents.py`, `index.py`, `model.py`,
  `cache.py`, `resolution.py`, `locate.py`, and `coverage.py`.
- `query_locate(path, query, ...)` (exported from `rhumb`), plus additive
  `query_codebase(..., kinds=, min_relevance=, per_kind=, model=, offline=,
  require_vectors=, cache=, rebuild_index=, diagnostics=)`.
  `diagnostics` is a `-v` sink; stdout stays the pure envelope.
- CLI: `--intent locate`, `--kind`, `--per-kind`, `--min-relevance`, `--model`,
  `--offline`, `--require-vectors`, `--no-cache`, `--rebuild-index`.
- Envelope additions (additive to v1): `answer.kind = "locate"`,
  `answer.target_resolution`, `results[].data.match`, `file`/`framework`/`gap`
  result kinds, `projects[].document_count`, and the unresolved kinds
  `no_results`, `no_results_incomplete`, `semantic_search_limited`,
  `kind_hint_unmet`, `index_truncated`.
- `rhumb --warmup [PATH]` provisions the pinned model (and, with a path, that
  project's document vectors) without asking a question. `--no-vectors` opts a
  query out of the model; `query_codebase(..., vectors=)` and
  `query_locate(..., vectors=)` mirror it.
- Diagnostics: the lexical-fallback warning is printed on stderr even without
  `-v`, and `diagnostics["vector_note"]` names the cause for API callers.
- Python backend endpoints: `rhumb <path> --endpoints` extracts HTTP endpoints
  from **FastAPI**, **Flask**, and **Django** projects with the standard-library
  `ast`, without installing, importing, or executing the app. Router/blueprint
  prefixes and include/`register_blueprint`/`include()` trees are composed into
  canonical paths (`<int:pk>`, `{pk}`, `(?P<pk>…)` → `/{pk}`). Detection reads
  `pyproject.toml`, `requirements*.txt`, `Pipfile`, `setup.py`, and `setup.cfg`,
  falling back to an import scan. Undecidable routes are gaps, not guesses.
- `src/rhumb/endpoints/`: `types.py`, `detect.py`, `python_source.py`,
  `python_web.py` (FastAPI/Flask), `django.py`, `extract.py`, `registry.py`.
- `extract_endpoints()` and `get_endpoint_extractor()` (exported from `rhumb`).
- `journeys/parse_js.py::extract_symbols()` (top-level declarations/exports).
- `model2vec` ships in the base install and semantic retrieval is **on by
  default**. `rhumb --warmup` (optionally with a path) fetches the ~33 MB pinned
  weights and, for a path, that project's document vectors. Missing weights fall
  back to lexical with a stderr warning plus `semantic_search_limited` and a
  `capabilities[semantic_search].reason` naming the cause; `--require-vectors`
  makes any fallback an error and `--no-vectors` skips the encoder entirely.
  `pip install "rhumb[query]"` still resolves: the `query` extra is now empty.
- Per-project query cache (metadata + vectors, content-hash manifest, atomic
  writes, stale-lock recovery, no source or query text).
- `scripts/calibrate_relevance.py`, `scripts/bench_index.py`,
  `tests/eval/` (calibration + acceptance sets), and
  `RHUMB_RUN_EVAL=1 uv run pytest -m eval -q`.
- Docs: `docs/wave-3-model.md`, `docs/wave-3-baseline.md`,
  `docs/wave-3-eval.md`, `docs/wave-3-semble-decision.md`.
- `bench/token_economics/`: instrumentation-task cost benchmark against a
  no-tool agent loop and Graphify. `measure.py` is the deterministic payload
  comparison, `agent_bench.py` the model loop, `summarize.py` the total-token /
  cost aggregation. `docs/token-economics.md` records the pilot (production
  TanStack app, Sonnet 5.5, 3 runs): Rhumb uses 44% fewer tokens and is 42%
  cheaper than grep/read, 46% fewer / 42% cheaper than Graphify.

### Deferred

- `journey` is not a locate result kind in Wave 3. A journey document duplicates
  a route document's paths, and funnels already attach to route/event results;
  adding the kind later does not break the schema (result kinds are additive).

### Added (Wave 2)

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

### Added (Wave 3.5)

- TanStack nav-config extraction: `{label,to}` records inside arrays, including
  objects nested in an array element (`AGENTS[i].parent`), emit `nav_config`
  edges. Non-array `{id,to}` objects and external URLs are ignored.
- Anchor navigation: `<a href="/x">` and `<a href="#/x">` emit `anchor` edges;
  bare fragments and external URLs are skipped. `#/x` no longer collapses to `/`.
- Concrete literal → `$param` route matching
  (`/agent/helix_orchestrator` → `/agent/$agentId`), with tie → no edge.
- One `normalize_nav_literal` shared by Link, anchor, and config paths.
- File-lookup token guard: a `file` result must share a token with the document
  (exact or typo-level fuzzy; long prefixes such as `marketing`/`market` are not
  evidence). Kills real char-ngram false positives; `--min-relevance` bypasses.
- Stat-manifest cache fast path (size/mtime/ctime), content verification on any
  stat change, and `RHUMB_NO_STAT_CACHE=1` as an escape hatch.
- One-entry in-process index LRU for repeated (MCP-style) locate calls; bypassed
  for `--no-cache` / `--rebuild-index`, invalidated by stat hashes.
- `scripts/audit_nav.py`: route parity, literal recall, edge kinds, target
  funnels, locate negatives, warm timings for any TanStack repo.
- `tests/test_nav_wave35.py` and `write_tanstack_nav_app` (outside `FIXTURES`).

### Changed (Wave 3.5)

- `no_inbound_edges` messages now name the project's extraction-gap count.
- TanStack `--journey` output on real apps gains edges/ends from config arrays,
  anchors, and param matching. The envelope schema is unchanged; the Wave 3.5
  fixture is not in the golden set.
- `evidence[].method` accepts `nav_edge:anchor`.

### Fixed (from real-repo evaluation)

- TanStack navigation scanning no longer crashes on a non-UTF-8 source file; an
  undecodable file without a detector import is not counted as event-coverage
  loss.
- Flat TanStack file routes now report their real parent layout
  (`_shell.agents.tsx` -> `_shell.tsx`, `project.$projectId.settings.tsx` ->
  `project.$projectId.tsx`, `blog.$slug.tsx` -> `blog.tsx`). Previously every
  route reported `__root.tsx`.
- TanStack relative navigation `to="."` / `to=".."` / `./x` is resolved against a
  known source route (or ignored), instead of becoming a false `nav target not
  in route tree: /.` gap.
- Event scanning only parses files that actually import a detector module
  (PostHog/Segment/Firebase); a URL or marketing sentence containing
  "posthog"/"capture" no longer pays parse cost or becomes a false coverage
  failure.
- `framework.project_root_for_file()` normalizes with `abspath` instead of
  dereferencing every path, cutting a Windows syscall per file from the event
  scan and document builder.
- The static encoder is cached per process; an MCP-style server no longer pays
  ~0.9 s of model loading on every locate call.
- Tests: `tests/test_real_repo_regressions.py`.

### Changed

- Wave 3 changes prior route answers in exactly two more JSON paths:
  `capabilities[semantic_search].status/.reason` now report `skipped` /
  "no retrieval for an exact target" in every environment (installed extras do
  not change an exact funnel answer). The drift allowlist is five paths.
- Free text with no route token no longer stops at `event_not_found`: it tries
  the Wave 2 exact ladder, then retrieval. A miss is `no_results` or
  `no_results_incomplete` (never an absence claim), and a route-shaped token
  remains a terminal `target_not_found`.
- `--query`/`--target` with no route token now treats the text as an event
  target and returns an envelope (`event_not_found` or
  `event_not_found_incomplete`) instead of exiting 1. `--fail-on-empty` still
  exits 3 when nothing matched. (Wave 2 behaviour, superseded by Wave 3
  retrieval for free text.)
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
