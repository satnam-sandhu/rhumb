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
```

Only pytest is wired up. There is no committed ruff/mypy/lint config; do not
invent lint or typecheck steps. CI (`.github/workflows/workflow.yml`) runs
`uv sync --group dev` + `uv run pytest -q`, then publishes to PyPI on a GitHub
release. The `workflow.yml` filename is tied to the PyPI trusted-publisher
config — do not rename it.

## Layout and extension points

- `src/rhumb/journey.py` (singular) is orchestration/API for `--journey`, **not**
  a framework plugin. Plugins live in `src/rhumb/journeys/` (plural).
- `src/rhumb/query/` is the query layer: `funnels.py` (scopes, caps, absence),
  `intent.py` (text → intent/target, pure), `envelope.py` (shaping/ordering only),
  `render.py` (envelope → text only), `schema/` (the frozen contract).
  `query/` must never import `cli/` and must never print.
- Add a framework: new module in `journeys/` implementing
  `JourneyExtractor.extract() -> JourneyGraph`, one entry in `EXTRACTORS`
  (`journeys/registry.py`), and detection rules in `framework.py`.
- Plugins only produce routes/edges/gaps. Path enumeration, end-route grouping,
  and the JSON envelope are shared in `journeys/paths.py`; never fork them per
  framework. `journeys/types.py` is the shared contract.
- `journeys/parse_js.py` is the single JS/TS parser entry (tree-sitter; the
  TypeScript binder is a miss-path, not the default). Vue/Svelte SFC parsing
  belongs in their plugins, not here.
- `framework.py` scans every `package.json` (monorepo-aware) and returns the
  first matching framework in its priority order. `SKIP_DIRS` there also
  controls source scanning in `analysis.py`.

## Invariants and gotchas

- Gap-first is a product decision: unresolved routes/edges become
  `JourneyGap`s instead of guessed edges. Incomplete `ends` + non-empty `gaps`
  is expected output, not a bug — do not hide gaps or invent edges to fill it.
- `--journey` stdout must stay pure JSON; verbose/diagnostic output goes to
  stderr. The same holds for `--query`: stdout is the envelope, `-v` and text
  diagnostics are stderr, and `print_prerequisites` is stderr-only (it is
  exported, so that was an API-visible fix).
- Query answers must never overclaim absence. `no_path_in_graph` is the only
  reason that means the search was complete; `entries_truncated`,
  `enumeration_truncated`, and `no_path_within_max_depth` mean it was not. Caps
  and `top_k` are per project, and `paths_available` prevents silent omission.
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
- `--instrument` (PostHog) is an unimplemented stub; `run_instrument` only
  prints a message.
- `examples/tanstack-kitchen-sink/journeys.json` is checked-in CLI output.
  Regenerate it via that directory's README (requires cloning the external
  TanStack router repo), not from a local fixture, and don't hand-edit it.

## Frozen behavior (Wave 0)

The existing `--journey` contract is pinned by golden tests. `tests/golden/journey/`
holds expected **outputs** (not fixture apps, so this is not a fixture directory);
fixture apps stay inline in `tests/app_fixtures.py` under pytest `tmp_path`.

- Do not change `--journey` output, `extract_end_routes`, `extract_journeys`, or
  the `{"projects": …}` envelope without updating the goldens deliberately:
  `RHUMB_UPDATE_GOLDEN=1 uv run pytest tests/test_golden_journey.py`, then review
  the diff as a contract change.
- Baseline extraction timings live in `docs/wave-0-baseline.md`; compare against
  them before claiming a performance change.

## Tests

- Tests build fixtures inline with pytest `tmp_path` + `write_text` (a mini
  `package.json` plus route files). No fixture directories, network, or
  services; keep new tests self-contained the same way. Shared builders live in
  `tests/app_fixtures.py` and write into `tmp_path`, not into the repo.
- Coverage is per-framework route/nav extraction plus shared path/envelope
  behavior; run the full suite after touching shared code in `paths.py`.
