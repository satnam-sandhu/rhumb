"""Universal query envelope: builders, ordering, capability reporting.

This module only *shapes* data. It never reads a project, never prints, and
never re-derives facts. ``schema/query-envelope.v1.json`` is the authoritative
contract; if you add a key here, add it there (and in ``schema/README.md``).
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping, Sequence

from rhumb._version import __version__
from rhumb.journeys.types import RouteNode

SCHEMA_VERSION = "1"
MODE_QUERY = "query"

#: No retrieval in Wave 1: answers come from the extracted journey graph.
BACKEND_JOURNEY_GRAPH = "journey_graph"

ANALYZER_JOURNEY_GRAPH = "journey_graph"
ANALYZER_EVENT_GRAPH = "event_graph"

#: Capability id → wave that introduces it (None = available now).
CAPABILITY_WAVES: dict[str, int | None] = {
    "journey_graph": None,
    "event_graph": 2,
    "semantic_search": 3,
    "code_graph": 5,
    "runtime_validation": 7,
}

#: Which capabilities each intent needs. Wave 1 implements ``funnel`` only.
INTENT_CAPABILITIES: dict[str, tuple[str, ...]] = {
    "funnel": ("journey_graph",),
    "locate": ("semantic_search",),
    "architecture": ("code_graph",),
    "impact": ("code_graph",),
    "runtime": ("runtime_validation",),
}

IMPLEMENTED_INTENTS = frozenset({"funnel"})


def project_root_for(graph_root: Any, scan_root: Any) -> str:
    """POSIX path from the analysed root to the project; ``"."`` for the root.

    Deliberately different from the legacy ``--journey`` serializer, which uses
    the directory's basename. Query results need unique, stable ids across a
    monorepo, so nesting has to be preserved.
    """
    try:
        relative = graph_root.resolve().relative_to(scan_root.resolve())
    except ValueError:
        relative = graph_root
    as_posix = relative.as_posix()
    return as_posix if as_posix not in {"", "."} else "."


def filters_payload(
    *,
    scope: str,
    from_route: str | None,
    top_k: int,
    max_depth: int,
    max_paths_per_entry: int,
    max_paths_total: int,
    max_entries: int,
    event_calls: Sequence[str] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "kinds": None,
        "top_k": top_k,
        "per_kind": False,
        "min_relevance": None,
        "scope": scope,
        "from": from_route,
        "max_depth": max_depth,
        "max_paths_per_entry": max_paths_per_entry,
        "max_paths_total": max_paths_total,
        "max_entries": max_entries,
    }
    # Optional by policy: adding a *required* key is a breaking change, and a
    # route-only query has no custom detectors to report.
    if event_calls:
        payload["event_calls"] = list(event_calls)
    return payload


def capability_rows(
    intent: str,
    *,
    journey_graph_status: str = "used",
    journey_graph_reason: str | None = None,
    event_graph_status: str = "skipped",
    event_graph_reason: str | None = "no event target in this query",
    extra_required: Sequence[str] = (),
) -> list[dict[str, Any]]:
    """Report every capability this intent could use, available or not.

    Availability is per build; usage is per query. ``unavailable`` means this
    build cannot run it at all (it lands in a later wave), while ``skipped`` means
    it exists and this query did not need it.
    """
    required = set(INTENT_CAPABILITIES.get(intent, ())) | set(extra_required)
    rows: list[dict[str, Any]] = []
    for capability, wave in CAPABILITY_WAVES.items():
        if capability == "journey_graph":
            status = journey_graph_status
            reason = journey_graph_reason
        elif capability == "event_graph":
            status = event_graph_status
            reason = event_graph_reason
        else:
            status = "unavailable"
            reason = f"introduced in Wave {wave}"
        rows.append(
            {
                "id": capability,
                "required": capability in required,
                "status": status,
                "reason": reason,
            }
        )
    return rows


def evidence_row(
    *,
    source_file: str,
    source_line: int,
    method: str,
    confidence: str,
    analyzer: str = ANALYZER_JOURNEY_GRAPH,
) -> dict[str, Any]:
    return {
        "source_file": source_file,
        "source_line": source_line,
        "analyzer": analyzer,
        "method": method,
        "confidence": confidence,
    }


def dedupe_evidence(rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[tuple[Any, ...]] = set()
    unique: list[dict[str, Any]] = []
    for row in rows:
        key = (
            row["source_file"],
            row["source_line"],
            row["analyzer"],
            row["method"],
            row["confidence"],
        )
        if key in seen:
            continue
        seen.add(key)
        unique.append(row)
    return sorted(
        unique,
        key=lambda row: (
            row["source_file"],
            row["source_line"],
            row["method"],
            row["confidence"],
        ),
    )


def route_definition_evidence(route: RouteNode) -> dict[str, Any]:
    return evidence_row(
        source_file=route.source_file,
        source_line=route.source_line,
        method="route_definition",
        confidence=route.confidence.value,
    )


def route_result(
    *,
    route: RouteNode,
    project_root: str,
    framework: str,
    funnels: Mapping[str, Any],
    truncated: bool,
    depth_limited: bool,
    paths_available: int,
    evidence: Sequence[dict[str, Any]],
    page_file: str | None = None,
) -> dict[str, Any]:
    return {
        "kind": "route",
        "id": f"route:{project_root}:{route.url_path}",
        "title": route.url_path,
        "project_root": project_root,
        "framework": framework,
        "score": None,
        "relevance": None,
        "data": {
            "route": route.url_path,
            "component": route.component,
            "page_file": page_file,
            "layout": route.layout,
            "is_index": route.is_index,
            "is_wildcard": route.is_wildcard,
            "confidence": route.confidence.value,
            "source_file": route.source_file,
            "source_line": route.source_line,
            "funnels": dict(funnels),
            "truncated": truncated,
            "depth_limited": depth_limited,
            "paths_available": paths_available,
        },
        "evidence": dedupe_evidence(evidence),
    }


def event_result(
    *,
    name: str,
    project_root: str,
    framework: str,
    call_sites: Sequence[Mapping[str, Any]],
    links: Sequence[Mapping[str, Any]],
    funnels: Mapping[str, Any],
    truncated: bool,
    depth_limited: bool,
    paths_available: int,
    evidence: Sequence[dict[str, Any]],
) -> dict[str, Any]:
    """One event, one project: every call site and every linked route."""
    first = call_sites[0]
    return {
        "kind": "event",
        "id": f"event:{project_root}:{name}",
        "title": name,
        "project_root": project_root,
        "framework": framework,
        "score": None,
        "relevance": None,
        "data": {
            "name": name,
            "callee": first["callee"],
            "source_file": first["source_file"],
            "source_line": first["source_line"],
            "call_sites": [dict(site) for site in call_sites],
            "links": [dict(link) for link in links],
            "linked_routes": [link["route"] for link in links],
            "funnels": dict(funnels),
            "truncated": truncated,
            "depth_limited": depth_limited,
            "paths_available": paths_available,
        },
        "evidence": dedupe_evidence(evidence),
    }


def project_block(
    *,
    framework: str,
    root: str,
    entries_considered: int,
    total_entries: int,
    entry_routes: Sequence[str],
    truncated: bool,
) -> dict[str, Any]:
    return {
        "framework": framework,
        "root": root,
        "entries_considered": entries_considered,
        "total_entries": total_entries,
        "entry_routes": list(entry_routes),
        "truncated": truncated,
    }


def route_subject(route: str) -> dict[str, Any]:
    return {"kind": "route", "route": route}


def event_subject(
    name: str,
    project_root: str,
    linked_routes: Sequence[str],
) -> dict[str, Any]:
    return {
        "kind": "event",
        "name": name,
        "project_root": project_root,
        "linked_routes": list(linked_routes),
    }


def answer(
    *,
    subject: Mapping[str, Any],
    project_roots: Sequence[str],
    path_count: int,
    paths_available: int,
    confidence: str,
    truncated: bool,
    depth_limited: bool,
) -> dict[str, Any]:
    return {
        "kind": "funnel",
        "subject": dict(subject),
        "project_roots": sorted(project_roots),
        "path_count": path_count,
        "paths_available": paths_available,
        "confidence": confidence,
        "truncated": truncated,
        "depth_limited": depth_limited,
    }


def unresolved_row(
    *,
    kind: str,
    project_root: str | None,
    message: str,
    source_file: str | None = None,
    source_line: int | None = None,
    max_depth: int | None = None,
    candidates: Sequence[str] | None = None,
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "kind": kind,
        "project_root": project_root,
        "message": message,
    }
    if source_file is not None:
        row["source_file"] = source_file
    if source_line is not None:
        row["source_line"] = source_line
    if max_depth is not None:
        row["max_depth"] = max_depth
    if candidates is not None:
        row["candidates"] = list(candidates)
    return row


def sort_unresolved(rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(
        rows,
        key=lambda row: (
            row.get("project_root") or "",
            row.get("kind") or "",
            row.get("source_file") or "",
            row.get("source_line") or 0,
            row.get("message") or "",
        ),
    )


def sort_gaps(rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(
        rows,
        key=lambda row: (
            row.get("project_root") or "",
            row.get("source_file") or "",
            row.get("source_line") or 0,
            row.get("message") or "",
        ),
    )


def sort_results(results: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Order without a relevance score: kind, project, title, id.

    ``score`` is null until retrieval lands (Wave 3), so score-desc ordering
    cannot apply yet; this key is the frozen fallback.
    """
    return sorted(
        results,
        key=lambda row: (
            row.get("kind") or "",
            row.get("project_root") or "",
            row.get("title") or "",
            row.get("id") or "",
        ),
    )


def counts_by_kind(results: Iterable[dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for row in results:
        kind = row.get("kind", "")
        counts[kind] = counts.get(kind, 0) + 1
    return counts


def envelope(
    *,
    query: str | None,
    intent: str,
    intent_confidence: float,
    filters: Mapping[str, Any],
    projects: Sequence[dict[str, Any]],
    answer_payload: dict[str, Any] | None,
    results: Sequence[dict[str, Any]],
    unresolved: Sequence[dict[str, Any]],
    gaps: Sequence[dict[str, Any]],
    journey_graph_status: str = "used",
    journey_graph_reason: str | None = None,
    event_graph_status: str = "skipped",
    event_graph_reason: str | None = "no event target in this query",
    extra_required: Sequence[str] = (),
) -> dict[str, Any]:
    """Assemble the one envelope every query mode returns."""
    ordered_results = sort_results(results)
    return {
        "schema_version": SCHEMA_VERSION,
        "mode": MODE_QUERY,
        "rhumb_version": __version__,
        "query": query,
        "backend": BACKEND_JOURNEY_GRAPH,
        "model": None,
        "intent": intent,
        "intent_confidence": intent_confidence,
        "filters": dict(filters),
        "projects": sorted(projects, key=lambda row: row["root"]),
        "counts": counts_by_kind(ordered_results),
        "answer": answer_payload,
        "capabilities": capability_rows(
            intent,
            journey_graph_status=journey_graph_status,
            journey_graph_reason=journey_graph_reason,
            event_graph_status=event_graph_status,
            event_graph_reason=event_graph_reason,
            extra_required=extra_required,
        ),
        "results": ordered_results,
        "unresolved": sort_unresolved(unresolved),
        "gaps": sort_gaps(gaps),
    }
