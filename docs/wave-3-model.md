# Wave 3 model spike — pinned encoder

**Recorded:** 2026-11-20
**Purpose:** pin the optional vector backend before building the adapter, cache
key, and eval, so "the model" is a constant rather than a moving target.

## Decision

| | |
|---|---|
| Package | `model2vec==0.10.0` |
| Model | `minishlab/potion-code-16M-v2` |
| Hugging Face revision | `e9d2a44ca6a05ac6685f3b23709ea57eb7352d5b` |
| Licence | MIT (`license:mit` on the model card) |
| Dimensions | 256 |
| Download | one-time, via the standard Hugging Face cache |

The constants live in `src/rhumb/query/model.py`. Every envelope records
`{name, revision, model2vec}` so an answer is reproducible; a `--model` override
is recorded with `revision: "unpinned"` rather than pretending otherwise.

## Spike checks

- `StaticModel.from_pretrained` accepts a local snapshot path; loading a
  `snapshot_download(..., revision=...)` snapshot is how the revision is pinned
  (`from_pretrained` itself has no `revision` argument).
- `encode()` returns `numpy.ndarray` of shape `(n, 256)`; the adapter converts to
  `list[list[float]]` and normalises for cosine.
- Sanity similarity: `"payment completed"` vs `"paying"` = 0.408, so the
  semantic half can bridge wording that the lexical half cannot.
- `local_files_only=True` raises when weights are not cached; the CLI maps that
  to exit 1 with pre-cache instructions (`--offline`).
- Windows note: Hugging Face prints a symlink warning because Developer Mode is
  off. It is a warning, not a failure; caching still works.

## Fallback

If this model is withdrawn or its licence changes before release, pick another
pinned `minishlab` potion model, record its commit here, and re-run
`scripts/calibrate_relevance.py` plus `RHUMB_RUN_EVAL=1 uv run pytest -m eval -q`.
Thresholds are calibrated per model revision; they are not portable.

## Licence audit

`model2vec` is MIT; the model card declares MIT. No hosted inference and no
remote code execution are involved: weights are loaded from a pinned snapshot.
