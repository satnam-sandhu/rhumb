# Wave 0 baseline — extraction cost before query work

**Recorded:** 2026-11-19
**Purpose:** freeze a "before" number so Wave 1's refactor of `paths.py` and the
`all_entries` scope can be compared against something real instead of guesses.

## Method

`extract_end_routes(app)` (i.e. the whole `--journey` path: scan → detect →
extract routes → scan nav → enumerate paths → serialize), warm interpreter,
3 runs per app, median reported. No assertions — this is a record, not a gate.

Fixtures are the inline apps in `tests/app_fixtures.py`. The synthetic apps are
generated TanStack Router trees where every route links to the next, so the
route count is the input size and the depth cap (5) bounds the output.

## Environment

| | |
|---|---|
| OS | Windows 11 |
| CPU | 11th Gen Intel Core i9-11900H @ 2.50 GHz |
| RAM | 16 GB |
| Python | 3.11.9 |
| Rhumb | 0.1.0 (working tree at Wave 0) |

## Results

| Fixture | Files | Ends | Gaps | Median | Min | Max |
|---|---|---|---|---|---|---|
| `react_router` | 9 | 2 | 1 | 29.8 ms | 27.8 ms | 36.6 ms |
| `tanstack_router` | 5 | 2 | 0 | 28.4 ms | 26.0 ms | 48.1 ms |
| `expo_router` | 5 | 2 | 0 | 13.5 ms | 9.1 ms | 14.9 ms |
| `tanstack_synthetic_50` | 52 | 5 | 0 | 120.3 ms | 109.6 ms | 120.7 ms |
| `tanstack_synthetic_200` | 202 | 5 | 0 | 440.1 ms | 407.4 ms | 479.1 ms |

## Reading

- Small apps sit at ~14–30 ms; the interchange cost is interpreter + tree-sitter
  import, not extraction.
- Cost scales roughly linearly with file count: ~2.2 ms/file at 202 files,
  ~2.3 ms/file at 52 files. **Any Wave 1 work that re-parses per entry would
  multiply this**, which is why `all_entries` enumerates on an already-built
  graph instead of re-extracting per entry.
- `ends` stops growing at 5 for the synthetic chains because `max_depth=5`
  bounds steps, not because routes are missing. That is expected output, not a
  gap (see `AGENTS.md`).
- 440 ms for 202 files leaves headroom for the ~2000-path `all_entries` worst
  case, but it means per-entry work must stay in the adjacency/enumeration
  layer, never in the parse layer.

## Reproduce

The measurement script is intentionally not committed (it writes outside the
repo). Equivalent command shape:

```bash
uv run pytest -q                      # 61 tests at Wave 0 close
uv run rhumb tests-fixture --journey  # manual spot check
```

Regenerate goldens after intentional output changes:

```bash
RHUMB_UPDATE_GOLDEN=1 uv run pytest tests/test_golden_journey.py
```

## Post-fix measurement — real repo, same day

The table above was recorded before the traversal fix. On a real TanStack Router
app (`helix/dashboard`: 447 source files, 43 routes, 67 nav edges, 9 gaps):

| Phase | Before | After |
|---|---|---|
| `scan_project` (file walk) | 18 769 ms | 10 ms |
| `detect_all_frameworks` | 2 496 ms | 14 ms |
| `extract_journeys` (parse + nav) | 18 429 ms | 392 ms |
| **end-to-end `--journey`** | **44 611 ms** | **~420–690 ms** |

Cause: `Path.rglob` descended into `node_modules` and filtered afterwards.
Traversal now prunes `SKIP_DIRS` during the walk. The fix is output-preserving —
the pre-refactor goldens still pass unchanged.

Lesson for Wave 2+: any new directory walk must use `framework.iter_files()`.

