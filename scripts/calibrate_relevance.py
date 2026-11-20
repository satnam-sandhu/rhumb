"""Diagnostic per-document calibration from the calibration query set.

Prints candidate ``DEFAULT_MIN_RELEVANCE`` / ``LEXICAL_MIN_RELEVANCE`` blocks and
the sample counts. The committed thresholds are chosen at **query level** (every
negative query must stay empty, then top-1 is maximised); per-document F1 on a
tiny corpus is noisy and would raise the event gate above a query the demo
requires. Treat this output as evidence, not as an auto-apply step.

The acceptance set is never read here.
"""

from __future__ import annotations

import json
import sys
from collections import defaultdict
from pathlib import Path

from rhumb.query.locate import run_retrieval

EVAL_DIR = Path(__file__).parent.parent / "tests" / "eval"
APP = Path(__file__).parent.parent / "examples" / "events-shop"
MAX_FALSE_POSITIVE_RATE = 0.2


def collect() -> dict[str, list[tuple[float, float | None, bool]]]:
    samples: dict[str, list[tuple[float, float | None, bool]]] = defaultdict(list)
    for item in json.loads((EVAL_DIR / "queries_calibration.json").read_text(encoding="utf-8")):
        if not item["expected"]:
            continue
        run, hits = run_retrieval(
            APP,
            item["query"],
            kinds=[item["kind"]],
            top_k=100,
            min_relevance=0.0,
            cache=True,
        )
        for hit in hits:
            label = hit.document.title in item["expected"]
            samples[item["kind"]].append((hit.lexical, hit.vector, label))
    return samples


def choose(values: list[tuple[float, bool]]) -> tuple[float, float]:
    """Pick a threshold maximising F1 with FPR <= 5%."""
    positives = [score for score, label in values if label]
    negatives = [score for score, label in values if not label]
    if not positives:
        return 0.5, 0.0
    candidates = sorted({round(score, 3) for score, _ in values})
    best = (0.0, 0.0, 0.0)  # threshold, f1, fpr
    for threshold in candidates:
        tp = sum(1 for score in positives if score >= threshold)
        fp = sum(1 for score in negatives if score >= threshold)
        fn = len(positives) - tp
        fpr = fp / max(1, len(negatives))
        if fpr > MAX_FALSE_POSITIVE_RATE:
            continue
        precision = tp / max(1, tp + fp)
        recall = tp / max(1, tp + fn)
        f1 = 2 * precision * recall / max(1e-9, precision + recall)
        if f1 >= best[1]:
            best = (threshold, f1, fpr)
    return best[0], best[2]


def main() -> int:
    samples = collect()
    vector_block: dict[str, float] = {}
    lexical_block: dict[str, float] = {}
    for kind in sorted(samples):
        lexical_values = [(score, label) for score, _, label in samples[kind]]
        vector_values = [
            (score, label) for _, score, label in samples[kind] if score is not None
        ]
        lexical_block[kind] = choose(lexical_values)[0]
        vector_block[kind] = choose(vector_values)[0] if vector_values else 0.32
        print(
            f"# {kind}: n={len(lexical_values)} "
            f"vector={vector_block[kind]} lexical={lexical_block[kind]}"
        )
    print("DEFAULT_MIN_RELEVANCE =", json.dumps(vector_block, indent=4))
    print("LEXICAL_MIN_RELEVANCE =", json.dumps(lexical_block, indent=4))
    return 0


if __name__ == "__main__":
    sys.exit(main())
