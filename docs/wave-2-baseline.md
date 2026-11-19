# Wave 2 baseline — event-scan cost

**Recorded:** 2026-11-19
**Purpose:** record what the event scan costs next to the journey extraction it
piggybacks on, so a later change can be compared against a number instead of a
feeling. No assertions — this is a record, not a gate.

## Method

For each fixture, in one warm interpreter, three runs of
`extract_journeys(ctx, build_paths=False)` and three runs of
`extract_events(ctx)`; medians reported. Both stages read the same
`AnalysisContext`, so the difference is extraction work only, not scan/detect.

The event scan reads every corpus file and parses only those that contain a
detector module marker or a custom callee string, so an analytics-free app pays
read cost, not parse cost.

## Environment

| | |
|---|---|
| OS | Windows 11 |
| CPU | 11th Gen Intel Core i9-11900H @ 2.50 GHz |
| RAM | 16 GB |
| Python | 3.11.9 |
| Rhumb | 0.1.0 (working tree at Wave 2) |

## Results

| Fixture | Files | Journey (median) | Event scan (median) | Ratio |
|---|---|---|---|---|
| `examples/events-shop` | 11 | 6.6 ms | 12.7 ms | 1.92× |
| `events` (inline fixture) | 12 | 9.0 ms | 14.3 ms | 1.58× |
| `tanstack_router` | 5 | 6.4 ms | 2.6 ms | 0.40× |
| `tanstack_synthetic_200` | 201 | 192.5 ms | 147.0 ms | 0.76× |

## Reading

- The ratio is noisy at small sizes: at ~7 ms of journey work, interpreter and
  tree-sitter import overhead dominates both stages. The absolute numbers
  (12–15 ms) are the meaningful ones for small apps.
- On a synthetic 200-route app the event scan is **cheaper** than journey
  extraction (0.76×), because most files contain no analytics marker and are
  read but not parsed.
- Event scanning only runs for event targets. A route-only `--query` never pays
  any of this, which is also why Wave 1 route answers keep their latency.
- A file above 512 KB, an unsupported SFC, a parse failure, or a capture outside
  every project does not slow the scan down; it lowers coverage and is reported
  in `unresolved` (see `src/rhumb/query/schema/README.md`).

## Repeat

```bash
uv run python - <<'PY'
import statistics, time
from pathlib import Path
from rhumb.analysis import run_prerequisites
from rhumb.events import extract_events
from rhumb.journey import extract_journeys

ctx = run_prerequisites(Path("examples/events-shop"))
journey, events = [], []
for _ in range(3):
    started = time.perf_counter(); extract_journeys(ctx, build_paths=False); journey.append((time.perf_counter() - started) * 1000)
    started = time.perf_counter(); extract_events(ctx); events.append((time.perf_counter() - started) * 1000)
print("journey", statistics.median(journey), "events", statistics.median(events))
PY
```
