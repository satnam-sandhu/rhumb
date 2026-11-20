"""Wave 3 acceptance harness.

Run the real pinned model, not a fake encoder:

    RHUMB_RUN_EVAL=1 uv run pytest tests/test_eval_wave3.py -q
    uv run python tests/eval/run_eval.py

Only the query JSON is checked in; fixture apps come from tests/app_fixtures.py
or the checked-in examples/events-shop demo.
"""

from __future__ import annotations

import json
from pathlib import Path

from rhumb.query.locate import query_locate

EVAL_DIR = Path(__file__).parent
REPO = EVAL_DIR.parents[1]
EVENTS_SHOP = REPO / "examples" / "events-shop"


def load(name: str) -> list[dict]:
    return json.loads((EVAL_DIR / name).read_text(encoding="utf-8"))


def run(queries: list[dict]) -> dict:
    positives: dict[str, list[dict]] = {}
    negatives: list[dict] = []
    for item in queries:
        if not item["expected"]:
            payload = query_locate(
                EVENTS_SHOP,
                item["query"],
                top_k=item["top_k"],
            )
            negatives.append(
                {
                    "query": item["query"],
                    "results": [result["title"] for result in payload["results"]],
                }
            )
            continue
        payload = query_locate(
            EVENTS_SHOP,
            item["query"],
            kinds=[item["kind"]],
            top_k=item["top_k"],
        )
        titles = [result["title"] for result in payload["results"]]
        positives.setdefault(item["kind"], []).append(
            {
                "query": item["query"],
                "expected": item["expected"],
                "titles": titles,
                "top1": bool(titles and titles[0] in item["expected"]),
                "top3": any(title in item["expected"] for title in titles[:3]),
            }
        )
    return {"positives": positives, "negatives": negatives}


def summarize(report: dict) -> dict:
    out: dict = {}
    for kind, rows in report["positives"].items():
        out[kind] = {
            "count": len(rows),
            "top1": round(sum(row["top1"] for row in rows) / len(rows), 3),
            "top3": round(sum(row["top3"] for row in rows) / len(rows), 3),
            "misses": [row["query"] for row in rows if not row["top1"]],
        }
    out["false_positives"] = [
        row for row in report["negatives"] if row["results"]
    ]
    return out


if __name__ == "__main__":
    for name in ("queries_calibration.json", "queries_acceptance.json"):
        report = run(load(name))
        print(name)
        print(json.dumps(summarize(report), indent=2))
