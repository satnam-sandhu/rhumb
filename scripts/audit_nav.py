"""Audit navigation extraction against a real TanStack Router repo.

    uv run python scripts/audit_nav.py <repo> [--target /agents] [--negative "..."]

Prints route parity vs ``routeTree.gen.ts``, static literal recall, edge counts by
kind, funnel answers for requested targets, locate results for negative queries,
and warm in-process timings. Exits 0; this is an evidence tool, not a CI gate.
"""

from __future__ import annotations

import argparse
import json
import re
import statistics
import time
from collections import Counter
from pathlib import Path

from rhumb.analysis import run_prerequisites
from rhumb.journey import extract_journeys
from rhumb.journeys.tanstack_router import match_route_pattern, normalize_nav_literal
from rhumb.query.funnels import query_funnel
from rhumb.query.locate import query_locate

LITERAL_PATTERNS = (
    re.compile(r"""to=["']([^"']+)["']"""),
    re.compile(r"""to:\s*["']([^"']+)["']"""),
    re.compile(r"""href=["']([^"']+)["']"""),
)


def normalize(path: str) -> str:
    if path in {"", "/"}:
        return "/"
    return "/" + path.strip("/")


def route_tree_paths(repo: Path) -> set[str]:
    tree = repo / "src" / "routeTree.gen.ts"
    if not tree.is_file():
        return set()
    text = tree.read_text(encoding="utf-8")
    return {normalize(match) for match in re.findall(r"fullPath: '([^']*)'", text)}


def literal_targets(repo: Path) -> set[str]:
    targets: set[str] = set()
    for path in repo.joinpath("src").rglob("*"):
        if path.suffix not in {".ts", ".tsx", ".js", ".jsx"}:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        for pattern in LITERAL_PATTERNS:
            for raw in pattern.findall(text):
                if not raw.startswith(("/", "#/")):
                    continue
                normalized = normalize_nav_literal(raw)
                if normalized is not None:
                    targets.add(normalized)
    return targets


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("repo", type=Path)
    parser.add_argument("--target", action="append", default=[])
    parser.add_argument("--negative", action="append", default=[])
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    repo = args.repo.resolve()

    graph = extract_journeys(run_prerequisites(repo))[0]
    rhumb_paths = {normalize(route.url_path) for route in graph.routes}
    tree_paths = route_tree_paths(repo)
    edge_targets = {normalize(edge.to_path) for edge in graph.edges}
    literals = literal_targets(repo)
    # A concrete literal covered by a `$param` edge still counts as recalled.
    covered = {
        literal
        for literal in literals
        if literal in edge_targets
        or match_route_pattern(literal, rhumb_paths) in edge_targets
    }
    kinds = Counter(edge.kind for edge in graph.edges)

    report: dict = {
        "repo": str(repo),
        "routes": {
            "rhumb": len(rhumb_paths),
            "route_tree": len(tree_paths),
            "missing": sorted(tree_paths - rhumb_paths) if tree_paths else [],
            "extra": sorted(rhumb_paths - tree_paths) if tree_paths else [],
        },
        "edges": {
            "total": len(graph.edges),
            "by_kind": dict(sorted(kinds.items())),
            "distinct_targets": len(edge_targets),
        },
        "literal_recall": {
            "targets": len(literals),
            "covered": len(covered),
            "recall": round(len(covered) / len(literals), 3) if literals else None,
            "missing": sorted(literals - covered),
        },
        "gaps": {
            "total": len(graph.gaps),
            "dynamic": sum(1 for gap in graph.gaps if "dynamic" in gap.message),
            "unknown_target": sum(
                1 for gap in graph.gaps if "not in route tree" in gap.message
            ),
        },
        "targets": {},
        "negatives": {},
        "timing_ms": {},
    }

    for target in args.target:
        payload = query_funnel(repo, target, scope="all_entries")
        answer = payload["answer"]
        report["targets"][target] = {
            "path_count": (answer or {}).get("path_count"),
            "paths_available": (answer or {}).get("paths_available"),
            "unresolved": [row["kind"] for row in payload["unresolved"]],
        }

    for query in args.negative:
        payload = query_locate(repo, query, top_k=3)
        report["negatives"][query] = [
            {"kind": result["kind"], "title": result["title"]}
            for result in payload["results"]
        ]

    warm: list[float] = []
    for _ in range(5):
        started = time.perf_counter()
        query_locate(repo, "where is login", top_k=3)
        warm.append((time.perf_counter() - started) * 1000)
    report["timing_ms"]["locate_in_process_median"] = round(statistics.median(warm), 1)

    print(json.dumps(report, indent=2) if args.json else _text(report))
    return 0


def _text(report: dict) -> str:
    routes = report["routes"]
    recall = report["literal_recall"]
    lines = [
        f"repo: {report['repo']}",
        f"routes: rhumb={routes['rhumb']} route_tree={routes['route_tree']} "
        f"missing={routes['missing']} extra={routes['extra']}",
        f"edges: total={report['edges']['total']} kinds={report['edges']['by_kind']} "
        f"targets={report['edges']['distinct_targets']}",
        f"literal recall: {recall['covered']}/{recall['targets']} = {recall['recall']}",
        f"literal targets missing edges: {recall['missing']}",
        f"gaps: {report['gaps']}",
        f"targets: {json.dumps(report['targets'], indent=2)}",
        f"negatives: {json.dumps(report['negatives'], indent=2)}",
        f"warm locate median: {report['timing_ms']['locate_in_process_median']} ms",
    ]
    return "\n".join(lines)


if __name__ == "__main__":
    raise SystemExit(main())
