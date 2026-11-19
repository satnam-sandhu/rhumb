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
```

Only pytest is wired up. There is no committed ruff/mypy/lint config; do not
invent lint or typecheck steps. CI (`.github/workflows/workflow.yml`) runs
`uv sync --group dev` + `uv run pytest -q`, then publishes to PyPI on a GitHub
release. The `workflow.yml` filename is tied to the PyPI trusted-publisher
config — do not rename it.

## Layout and extension points

- `src/rhumb/journey.py` (singular) is orchestration/API for `--journey`, **not**
  a framework plugin. Plugins live in `src/rhumb/journeys/` (plural).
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
  stderr.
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

## Tests

- Tests build fixtures inline with pytest `tmp_path` + `write_text` (a mini
  `package.json` plus route files). No fixture directories, network, or
  services; keep new tests self-contained the same way.
- Coverage is per-framework route/nav extraction plus shared path/envelope
  behavior; run the full suite after touching shared code in `paths.py`.
