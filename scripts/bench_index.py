"""Measure Wave 3 index/query cost. Measurement only -- no budget gate.

    uv run python scripts/bench_index.py [path]

Budgets live in Wave 8 (platform plan); this records cold vs warm cost on the
same machine so a later change has a number to compare against.
"""

from __future__ import annotations

import json
import statistics
import sys
import time
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from rhumb.query import cache as cache_mod  # noqa: E402
from rhumb.query import locate  # noqa: E402


def measure(path: Path, query: str, *, cache: bool, runs: int = 3) -> dict[str, float]:
    times: list[float] = []
    diagnostics: dict = {}
    for _ in range(runs):
        started = time.perf_counter()
        locate.query_locate(
            path,
            query,
            kinds=["route", "event", "file"],
            cache=cache,
            diagnostics=diagnostics,
        )
        times.append((time.perf_counter() - started) * 1000)
    return {
        "median_ms": round(statistics.median(times), 1),
        "min_ms": round(min(times), 1),
        "documents": diagnostics.get("document_count"),
        "cache": diagnostics.get("cache"),
        "vectors": diagnostics.get("vectors"),
    }


def main(argv: list[str]) -> int:
    path = Path(argv[1]) if len(argv) > 1 else Path("examples/events-shop")
    print(f"cache root: {cache_mod.cache_root()}")
    print(
        json.dumps(
            {
                "path": str(path),
                "cold": measure(path, "user paying", cache=False),
                "warm": measure(path, "user paying", cache=True),
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
