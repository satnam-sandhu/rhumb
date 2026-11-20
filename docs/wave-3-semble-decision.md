# Wave 3 decision — Semble benchmark

**Recorded:** 2026-11-20
**Exit criterion:** *Semble decision recorded.*

## Decision

**Do not adopt Semble as the Wave 3 retrieval backend, and do not add a Semble
adapter in Wave 3.** Keep native char n-gram TF-IDF + pinned `model2vec` vectors
with RRF. Revisit as an optional adapter in Wave 8, where the capability
protocol and adapter contract tests live.

## Why

1. **Scope.** Wave 3 promises locate and funnel-target resolution over Rhumb's
   own graph facts (routes, events, files, gaps). Native retrieval already meets
   every acceptance threshold on the fixture corpus; adding a second engine
   would add a dependency and a second failure mode without moving the exit
   criteria.
2. **Positioning.** The platform summary already warns that Semble owns local
   semantic code search. Rhumb's differentiator is the journey/event graph,
   event→route linking, and evidence, not the retriever. A Wave 8 adapter is the
   right place to offer Semble without making it the product.
3. **Licence and operational surface.** An adapter would need a licence audit,
   pinned versions, a health check, and fallback tests — Wave 8 deliverables.
   Wave 3 has no capability registry to put it behind.
4. **Reproducibility.** The pinned `model2vec` snapshot plus two calibrated
   threshold tables is auditable and local. Semble would introduce a second
   ranking distribution and a second calibration story during the same wave.

## What a future benchmark must show

If revisited in Wave 8, compare on the same fixture and acceptance set:

- top-1/top-3 per kind (route, event, file) and false positives on negatives;
- warm query latency and index build cost;
- offline behaviour and licence terms;
- whether Semble returns evidence at file/line granularity that Rhumb can cite.

Only then decide adopt/replace rather than wrap.

## Revisit trigger

Wave 8 adapter work, or a user-visible locate failure class that native retrieval
cannot fix (for example, a large multi-language corpus where static embeddings
are the bottleneck).
