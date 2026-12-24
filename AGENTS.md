# AGENTS.md

Rhumb is a Python 3.11+ library/CLI (`uv_build`, `src/` layout) that statically
extracts frontend route + navigation journey graphs from JS/TS source. No
runtime, no LLM in the extract path. User-facing docs: `README.md`;
plugin model: `docs/journey-architecture.md`.

## Commands

```bash
uv sync --group dev                                  # install (creates .venv)
uv run pytest -q                                     # full suite
uv run pytest tests/test_api.py -q                   # one file
uv run pytest tests/test_api.py::test_extract_end_routes_json_shape -q
uv run rhumb ./path/to/app --journey                 # JSON on stdout
uv run rhumb ./path/to/app --journey -v              # detail on stderr
uv run rhumb ./path/to/app --query "what leads to /checkout?"
uv run rhumb ./path/to/app --query "what leads to /checkout?" --format text
uv run rhumb ./path/to/app --event payment_completed
uv run rhumb ./path/to/app --query "what leads to payment_completed?"
uv run rhumb ./path/to/app --query "paying" --event-call trackEvent
uv run rhumb ./path/to/app --query "where is auth handled?"   # locate
uv run rhumb ./path/to/backend --endpoints           # Python FastAPI/Flask/Django
uv run rhumb ./path/to/backend --endpoints -v        # counts on stderr
uv run rhumb --warmup                              # fetch the pinned model (~33 MB)
RHUMB_RUN_EVAL=1 uv run pytest -m eval -q            # real-model acceptance gate
uv run python scripts/calibrate_relevance.py         # calibration diagnostics
uv run python scripts/audit_nav.py ./app \
  --target /agents --negative "where is kubernetes deployment"
```

Only pytest is wired up. There is no committed ruff/mypy/lint config; do not
invent lint or typecheck steps. CI (`.github/workflows/workflow.yml`) runs
`uv sync --group dev` + `uv run pytest -q`, then publishes to PyPI on a GitHub
release. The `workflow.yml` filename is tied to the PyPI trusted-publisher
config — do not rename it.

## Layout and extension points

- `src/rhumb/journey.py` (singular) is orchestration/API for `--journey`, **not**
  a framework plugin. Plugins live in `src/rhumb/journeys/` (plural).
- `src/rhumb/bundle/` is the agent-bundle writer (`--agent-bundle`): deterministic
  JSONL + manifest, token-bounded line chunks (`rhumb.token_window.v1`), and
  local pinned-model embeddings. No provider/model credentials or flags. It
  consumes `events.py`, `flags.py`, `handlers.py`, routes/journeys, and forces
  failure/abort on any embedding or validation error. Contract and deviations:
  `docs/agent-bundle.md`. `flags.py` mirrors the event detector/name-ladder
  rules (import-gated, unresolved names become gaps); `handlers.py` is an
  explicitly heuristic candidate extractor, not a proof graph. Never change
  `--journey` output for the bundle.
- `src/rhumb/query/` is the query layer: `funnels.py` (scopes, caps, absence,
  route *and* event targets), `intent.py` (text → intent/target, pure),
  `corpus.py` (scan/extract + optional event scan; the lower layer),
  `documents.py` (metadata-only `Document`s), `index.py` (char n-gram TF-IDF,
  RRF, per-kind gate), `model.py` (optional `model2vec` adapter + pinned
  constants), `cache.py` (per-project payload cache), `resolution.py`
  (candidates → one subject per project, pure), `locate.py` (locate pipeline +
  retrieval-backed funnel targeting), `coverage.py` (coverage/absence rows),
  `text.py` (normalization + query expansion, pure), `envelope.py`
  (shaping/ordering only), `render.py` (envelope → text only), `schema/` (the
  frozen contract). `query/` must never import `cli/` and must never print.
- `corpus.py` is lower than `funnels.py`: funnels may import corpus, never the
  reverse. Exactly one entry planner (`funnels._entry_plan`) and one path
  assembler (`funnels._funnel_for_route`) exist; locate imports them rather than
  forking. `query_codebase` dispatches `locate` before `_run`; `query_funnel`
  never dispatches.
- `src/rhumb/events.py` is the event graph: detector table, static name ladder,
  coverage counters, and event → route linking. It is envelope-agnostic — it
  returns absolute project directories and project-relative POSIX files, and the
  query layer maps them (`envelope.project_root_for`). It must not enumerate
  paths; event funnels reuse `query/funnels.py::_funnel_for_route` per linked
  route so there is one path assembler.
- Add a framework: new module in `journeys/` implementing
  `JourneyExtractor.extract() -> JourneyGraph`, one entry in `EXTRACTORS`
  (`journeys/registry.py`), and detection rules in `framework.py`.
- Plugins only produce routes/edges/gaps. Path enumeration, end-route grouping,
  and the JSON envelope are shared in `journeys/paths.py`; never fork them per
  framework. `journeys/types.py` is the shared contract.
- `journeys/parse_js.py` is the single JS/TS parser entry (tree-sitter; the
  TypeScript binder is a miss-path, not the default). Vue/Svelte SFC parsing
  belongs in their plugins, not here. Cross-file symbol work (`import` bindings,
  `resolve_relative_module`, barrel re-exports) lives here too; it never guesses
  a path for a file that does not exist.
- `journeys/route_files.py` owns file ↔ route mapping (`build_file_route_index`,
  `from_path_for_file`, `page_file_for_route`). Plugins and the event linker both
  use it; do not add another mapper, and never return a page file that is not on
  disk (a route *config* module is never a page).
- `framework.py` scans every `package.json` (monorepo-aware) and returns the
  first matching framework in its priority order. `SKIP_DIRS` there also
  controls source scanning in `analysis.py`; generated build/cache dirs
  (`.next`, `.svelte-kit`, `.expo`, …) belong in it, because locate indexes
  every corpus file as a `file` document. Do not add `.storybook`, `.github`,
  or other dot-dirs that hold real source.
- `src/rhumb/endpoints/` is the Python backend graph, deliberately separate from
  `journeys/`: endpoints have no navigation edges, so they must not be modelled
  as `RouteNode`s or enumerated by `journeys/paths.py`. `extract.py` owns
  detection → file assignment → plugin → JSON; `endpoints/paths.py` is the only
  path normalizer/prefix joiner; `python_source.py` is the only Python `ast`
  entry; `python_web.py` is one router-graph engine configured for FastAPI and
  Flask; `django.py` walks URLconf trees. Add a backend language/framework with
  a module implementing `EndpointExtractor.extract() -> EndpointGraph`, one
  `EXTRACTORS` entry (`endpoints/registry.py`), and dependency detection in
  `endpoints/detect.py`. Plugins only produce endpoints/gaps; they never format
  output and never fork prefix composition.
- `--endpoints` bypasses `run_prerequisites`/`analysis.scan_project` on purpose:
  a Python backend has no `package.json`, and `.py` is deliberately **not** in
  `CODE_EXTENSIONS`, so frontend journey/locate behavior cannot change.
- `bench/token_economics/` is measurement, not product code: `measure.py` is the
  deterministic discovery-cost proxy and `agent_bench.py` is the Anthropic
  tool-use loop. Nothing under `src/rhumb/` imports it; keep it stdlib-only
  (`anthropic` is pulled in on demand with `uv run --with anthropic`).

## Invariants and gotchas

- Token/cost claims come from `bench/token_economics/`. The deterministic proxy
  is not the claim — `agent_bench.py` is. Every published number names the repo
  shape, tool versions, commit, and date, quotes the `--format text` surface an
  agent actually pays for, and includes the task Rhumb does not win.
  `docs/token-economics.md` is the method and caveat log.

- Gap-first is a product decision: unresolved routes/edges become
  `JourneyGap`s instead of guessed edges. Incomplete `ends` + non-empty `gaps`
  is expected output, not a bug — do not hide gaps or invent edges to fill it.
- Endpoint extraction follows the same rule: a non-literal route path, an
  unresolved `include(...)`/`register_blueprint`, an unmounted router, or an
  unparseable file is a `gap`, never a guessed endpoint. Unmounted routers are
  emitted under their local prefix at `medium` confidence. Only `ast` runs — do
  not import or execute the analysed app, and do not shell out to
  `python`/`node`. `--endpoints` stdout is pure JSON (`-v` to stderr).
- `--journey` stdout must stay pure JSON; verbose/diagnostic output goes to
  stderr. The same holds for `--query`: stdout is the envelope, `-v` and text
  diagnostics are stderr, and `print_prerequisites` is stderr-only (it is
  exported, so that was an API-visible fix).
- Retrieval absence is not one thing either. A route-shaped token is terminal:
  a miss is `target_not_found` and never falls through to retrieval.
  `no_results` requires a complete document space **and** vectors; otherwise it
  is `no_results_incomplete` plus `semantic_search_limited` when the fallback was
  lexical-only. Ambiguity is per project and lists every gated candidate
  (`ambiguous_target`), never a forced top-1. Evidence rows keep their producing
  analyzer; `document_builder` is only for file/framework/gap rows, and a
  location-less gap may legitimately have `evidence: []`.
- TanStack navigation owns three non-obvious rules: config records need array
  ancestry plus a `label/title/name` sibling; anchors are literal `href` only
  (`#/x` is normalized, `#fragment` is skipped); a concrete literal may match a
  `$param` route only when the match is unique. All three are `from_path=None`
  shared chrome (`anchor` is HIGH, config/param MEDIUM). One
  `normalize_nav_literal` is the only nav literal normalizer.
- File locate results require token evidence in addition to the numeric gate
  (exact or typo-level fuzzy; long prefixes are rejected). The guard is
  file-kind only and lives in `HybridIndex.search`; `--min-relevance` bypasses
  it. Do not apply it to route/event semantic retrieval.
- Query cache has a stat fast path (size/mtime/ctime) with content-hash fallback
  and `RHUMB_NO_STAT_CACHE=1`; the one-entry index LRU is memory-only, bypassed by
  `cache=False`/`rebuild_index=True`, and keyed by stat hashes + model + builder.
- `query/index.py` thresholds are calibrated, never lowered at query time.
  Recalibrate with `uv run python scripts/calibrate_relevance.py` (calibration
  set only) and verify with `RHUMB_RUN_EVAL=1 uv run pytest -m eval -q` (separate
  acceptance set). `score`/`relevance` are non-null exactly when retrieval
  participated; exact-target funnel answers keep them null and keep their frozen
  ordering.
- Query answers must never overclaim absence. `no_path_in_graph` is the only
  reason that means the search was complete; `entries_truncated`,
  `enumeration_truncated`, and `no_path_within_max_depth` mean it was not. Caps
  and `top_k` are per project, and `paths_available` prevents silent omission.
  The same rule governs events: `event_not_found` only when coverage is complete,
  otherwise `event_not_found_incomplete`. `event_unlinked` is *not* an absence
  claim — journeys were never computed — so it must never be accompanied by a
  `no_path_*` row.
- Event names are resolved by a fixed ladder (literal → template → same-file
  const → same-file object property → imported const → barrel ≤ 2 hops →
  dynamic). A miss is `event_dynamic_name`, never a guessed name, and a detector
  only fires when its SDK module is imported in that file (`--event-call` is the
  explicit exception).
- Event → route linking returns *all* candidates: a shared layout links to every
  route using it, and a shared component is never collapsed to one route.
  `page_file` must be a file that exists; stem matching is a *link* method, not a
  page file.
- Wave 2 changes exactly three route-answer JSON paths (`data.page_file`,
  `capabilities[event_graph].status`, `.reason`). `tests/test_query_contract_drift.py`
  enforces that allowlist; extend it and `schema/README.md` together, never
  silently.
- `paths.py` owns adjacency/enumeration semantics. `query/funnels.py` calls
  `build_graph_index` + `enumerate_paths`; it must not fork DFS or shared-chrome
  attribution. `--journey` output is pinned by `tests/golden/journey/`.
- The query envelope is frozen by
  `src/rhumb/query/schema/query-envelope.v1.json`. Any shape change updates the
  schema **and** `src/rhumb/query/schema/README.md` (the authoritative deviation
  log); breaking changes bump `schema_version`.
- `extract_end_routes()` returns a JSON-serializable `dict`, not a string.
- `vue-router` and `sveltekit` are registered stubs that emit only a
  "not implemented yet" gap. `next`, `remix`, `angular`, and `vite-react` are
  detected but have no registered extractor; `extract_journeys` silently skips
  them while `-v` reports "not registered". Don't assume detection implies
  extraction.
- `--instrument` (PostHog) remains an unimplemented stub; `run_instrument` only
  prints a message. Event extraction does **not** go through it — it lives in
  `src/rhumb/events.py`.
- `examples/tanstack-kitchen-sink/journeys.json` is checked-in CLI output.
  Regenerate it via that directory's README (requires cloning the external
  TanStack router repo), not from a local fixture, and don't hand-edit it.
- `examples/events-shop/` is the Wave 2 demo app (routes + PostHog/Segment/
  Firebase captures). It needs no `npm install`; its README states the expected
  answers. Event *test* fixtures still live inline in `tests/app_fixtures.py`
  (`write_events_app`, `write_events_monorepo`) — they are deliberately not in
  `FIXTURES`, which the golden and framework-coverage tests parametrize over.

## Frozen behavior (Wave 0)

The existing `--journey` contract is pinned by golden tests. `tests/golden/journey/`
holds expected **outputs** (not fixture apps, so this is not a fixture directory);
fixture apps stay inline in `tests/app_fixtures.py` under pytest `tmp_path`.

- Do not change `--journey` output, `extract_end_routes`, `extract_journeys`, or
  the `{"projects": …}` envelope without updating the goldens deliberately:
  `RHUMB_UPDATE_GOLDEN=1 uv run pytest tests/test_golden_journey.py`, then review
  the diff as a contract change.
- Baseline extraction timings live in `docs/wave-0-baseline.md`; event-scan
  timings live in `docs/wave-2-baseline.md`. Compare against them before claiming
  a performance change. Route-only queries never run the event scan.

## Tests

- Tests build fixtures inline with pytest `tmp_path` + `write_text` (a mini
  `package.json` plus route files). No fixture directories, network, or
  services; keep new tests self-contained the same way. Shared builders live in
  `tests/app_fixtures.py` and write into `tmp_path`, not into the repo.
- The suite must never download model weights: `tests/conftest.py` disables the
  encoder (`model2vec_installed` → False) unless `RHUMB_RUN_EVAL=1`. Vector
  tests opt back in with the `fake_model` fixture in `tests/test_query_wave3.py`.
- Coverage is per-framework route/nav extraction plus shared path/envelope
  behavior; run the full suite after touching shared code in `paths.py`.
  Endpoint coverage lives in `tests/test_endpoints_python.py` (FastAPI, Flask,
  Django, detection, and CLI purity), built inline with `tmp_path` like the rest.
