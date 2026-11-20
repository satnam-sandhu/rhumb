# Wave 3 evaluation — measured acceptance

**Recorded:** 2026-11-20
**Backend:** `model2vec+lexical`
**Model:** `minishlab/potion-code-16M-v2` @ `e9d2a44ca6a05ac6685f3b23709ea57eb7352d5b`
**Harness:** `uv run python tests/eval/run_eval.py`

The calibration set (`tests/eval/queries_calibration.json`) is used only by
`scripts/calibrate_relevance.py`. The acceptance set
(`tests/eval/queries_acceptance.json`) is never read during calibration; a test
asserts the two sets do not overlap.

## Acceptance results

| Kind | Queries | Top-1 | Top-3 | Target |
|---|---|---|---|---|
| route | 5 | **1.00** | **1.00** | top-1 ≥ 0.70, top-3 ≥ 0.90 |
| event | 5 | **1.00** | **1.00** | top-1 ≥ 0.70, top-3 ≥ 0.90 |
| file | 4 | **1.00** | **1.00** | top-3 ≥ 0.80 |

Negative queries: 3 (`blockchain ledger`, `cooking recipe`, `weather forecast`);
**0 false positives** (`results == []` for each).

The demo query `my activation event is user paying` resolves to
`payment_completed` on `examples/events-shop` and returns
`/ → /cart → /checkout`.

## Calibration results (for context)

| Kind | Queries | Top-1 | Top-3 |
|---|---|---|---|
| route | 4 | 1.00 | 1.00 |
| event | 7 | 1.00 | 1.00 |
| file | 4 | 0.50 | 0.75 |

Calibration-only misses: `event name constants` falls below the file gate, and
`checkout page component` ranks `src/App.tsx` above
`src/pages/Checkout.tsx`. Calibration is allowed to be weaker; the acceptance
set (which is what the exit criteria name) is the gate.

## Thresholds

`src/rhumb/query/index.py` holds two tables because the measures have different
scales. The gate is:

```
pass iff (vector available AND vector >= vector[kind])
      OR (lexical >= lexical[kind])
```

| Kind | Vector | Lexical |
|---|---|---|
| event | 0.28 | 0.50 |
| route | 0.30 | 0.60 |
| file | 0.30 | 0.26 |
| gap | 0.30 | 0.48 |
| framework | 0.35 | 0.55 |

Wave 3.5 adds a file-kind admission guard on top of these numbers: a file must
also share a token with the document (exact or typo-level fuzzy, long prefixes
rejected). See `src/rhumb/query/schema/README.md` deviation 35. Acceptance was
re-run after the guard and remains 1.00/1.00/1.00 with zero false positives.

## Provisional-quality warning

The acceptance set has 4–5 positives per kind and 3 negatives, well under the
20-per-kind bar the plan set for treating thresholds as final. These results are
honest for **this corpus** (`examples/events-shop`: 6 routes, 7 statically
resolved events, 11 source files); they are not a claim about arbitrary apps.

Thresholds were chosen at **query level**: every negative query must stay empty,
then top-1 on the calibration set is maximised, with a floor that keeps the
documented demo working. `scripts/calibrate_relevance.py` reports per-document F1
as a diagnostic; on a corpus this small it proposes a higher event gate that
would reject the required `user paying` query, which is why it is not auto-applied.

Do not tune on the acceptance set. To improve the corpus, add fixtures from
`tests/app_fixtures.py` plus more negative queries, recalibrate, then re-run
`RHUMB_RUN_EVAL=1 uv run pytest -m eval -q`. Mark the new sample size here when
you do.

## What is deliberately not measured

- Latency (see `wave-3-baseline.md`; budgets are Wave 8).
- Cross-package linking, code graph, runtime reachability (later waves).
- Prose explanations; there is no LLM in this path.
