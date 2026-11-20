# Wave 3 baseline — index and query cost

**Recorded:** 2026-11-20
**Purpose:** record what hybrid retrieval costs, separating index work from model
load and full command wall time. Measurement only: the platform plan assigns
performance budgets to Wave 8, so there is no CI assertion here.

## Method

`uv run python scripts/bench_index.py examples/events-shop` runs a locate query
three times with `cache=False` (cold) and three times with `cache=True` (warm),
reporting medians. Each run is a fresh `query_locate()` call in one interpreter,
so the pinned model is loaded once.

## Environment

| | |
|---|---|
| OS | Windows 11 |
| CPU | 11th Gen Intel Core i9-11900H @ 2.50 GHz |
| RAM | 16 GB |
| Python | 3.11.9 |
| Rhumb | 0.1.0 (working tree at Wave 3) |
| Backend | `model2vec+lexical`, `minishlab/potion-code-16M-v2` @ `e9d2a44` |

## Results

Fixture: `examples/events-shop` (23 documents: routes, events, files, gap,
framework; 11 source files).

| Run | Median | Min | Documents | Cache | Vectors |
|---|---|---|---|---|---|
| Cold (no cache) | 254.4 ms | 253.5 ms | 23 | disabled | computed |
| Warm (cache hit) | 250.8 ms | 236.3 ms | 23 | 1 hit / 0 miss | cache |

## Reading

- Model load dominates at this corpus size: cold and warm differ by ~4 ms, so the
  cache saves document building/encoding but not process-level model load.
  The semantic-plan warm-query target (≤ 500 ms) is met on this machine.
- `documents=23` on both runs confirms the cache key covers the document builder
  version; an earlier cache built before `package.json` was excluded is not
  reused (`cache.BUILDER_VERSION` was bumped).
- At 1,000 documents the cold cost is expected to be index-bound; re-run this
  script before claiming any budget. If cold build exceeds a future budget,
  reduce the document cap or require `--rebuild-index` explicitly — do not ship
  an unbounded scan.
- Exact-target funnel queries do not run this pipeline at all: they build no
  documents and never import `model2vec` (tested).
