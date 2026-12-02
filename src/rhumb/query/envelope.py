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

#: Answers that come from the extracted journey graph, with no retrieval.
BACKEND_JOURNEY_GRAPH = "journey_graph"
#: Retrieval without vectors: a degraded run (weights unavailable or opted out).
BACKEND_LEXICAL = "lexical"
#: Retrieval with static vectors fused with lexical scoring.
BACKEND_MODEL2VEC = "model2vec+lexical"

ANALYZER_JOURNEY_GRAPH = "journey_graph"
ANALYZER_EVENT_GRAPH = "event_graph"
ANALYZER_DOCUMENT_BUILDER = "document_builder"

#: Capability id → wave that introduces it (None = available now).
#: Append-only: ``tests/test_query_contract_drift.py`` indexes into this list.
CAPABILITY_WAVES: dict[str, int | None] = {
    "journey_graph": None,
    "event_graph": 2,
    "semantic_search": 3,
    "code_graph": 5,
    "runtime_validation": 7,
}

#: Which capabilities each intent needs.
INTENT_CAPABILITIES: dict[str, tuple[str, ...]] = {
    "funnel": ("journey_graph",),
    "locate": ("semantic_search",),
    "architecture": ("code_graph",),
    "impact": ("code_graph",),
    "runtime": ("runtime_validation",),
}

#: Intents this build can answer. ``architecture``/``impact``/``runtime`` still
#: return an explicit unavailable-capability envelope.
IMPLEMENTED_INTENTS = frozenset({"funnel", "locate"})


def project_root_for(graph_root: Any, scan_root: Any) -> str:
    """POSIX path from the analysed root to the project; ``"."`` for the root."""
    try:
        relative = graph_root.resolve().relative_to(scan_root.resolve())
    except ValueError:
        relative = graph_root
    as_posix = relative.as_posix()
    return as_posix if as_posix not in {"", "."} else "."


def lexical_reason(note: str | None) -> str:
    """The ``semantic_search`` reason when retrieval ran without vectors.

    ``note`` names *why* (import missing, weights missing, explicitly disabled);
    a fallback that cannot name its cause would be indistinguishable from a
    silent downgrade.
    """
    return "lexical-only: " + (note or "model2vec not installed")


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
    kinds: Sequence[str] | None = None,
    per_kind: bool = False,
    min_relevance: object | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "kinds": list(kinds) if kinds is not None else None,
        "top_k": top_k,
        "per_kind": per_kind,
        "min_relevance": min_relevance,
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
    semantic_search: tuple[str, str | None],
    journey_graph_status: str = "used",
    journey_graph_reason: str | None = None,
    event_graph_status: str = "skipped",
    event_graph_reason: str | None = "no event target in this query",
    extra_required: Sequence[str] = (),
) -> list[dict[str, Any]]:
    """Report every capability this intent could use, available or not.

    ``semantic_search`` has no default: every call site must say whether
    retrieval ran, was skipped, or is unavailable in this environment. That keeps
    a stale "introduced in Wave 3" reason from ever shipping.
    """
    required = set(INTENT_CAPABILITIES.get(intent, ())) | set(extra_required)
    rows: list[dict[str, Any]] = []
    for capability, wave in CAPABILITY_WAVES.items():
        if capability == "journey_graph":
            status, reason = journey_graph_status, journey_graph_reason
        elif capability == "event_graph":
            status, reason = event_graph_status, event_graph_reason
        elif capability == "semantic_search":
            status, reason = semantic_search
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
    score: float | None = None,
    relevance: float | None = None,
    match: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    payload = {
        "kind": "route",
        "id": f"route:{project_root}:{route.url_path}",
        "title": route.url_path,
        "project_root": project_root,
        "framework": framework,
        "score": score,
        "relevance": relevance,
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
    if match is not None:
        payload["data"]["match"] = dict(match)
    return payload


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
    score: float | None = None,
    relevance: float | None = None,
    match: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """One event, one project: every call site and every linked route."""
    first = call_sites[0]
    payload = {
        "kind": "event",
        "id": f"event:{project_root}:{name}",
        "title": name,
        "project_root": project_root,
        "framework": framework,
        "score": score,
        "relevance": relevance,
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
    if match is not None:
        payload["data"]["match"] = dict(match)
    return payload


def file_result(
    *,
    project_root: str,
    framework: str,
    path: str,
    symbols: Sequence[str],
    imports: Sequence[str],
    evidence: Sequence[dict[str, Any]],
    score: float | None = None,
    relevance: float | None = None,
    match: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "kind": "file",
        "id": f"file:{project_root}:{path}",
        "title": path,
        "project_root": project_root,
        "framework": framework,
        "score": score,
        "relevance": relevance,
        "data": {
            "path": path,
            "symbols": list(symbols),
            "imports": list(imports),
            "match": dict(match) if match is not None else None,
        },
        "evidence": dedupe_evidence(evidence),
    }


def framework_result(
    *,
    project_root: str,
    framework: str,
    payload: Mapping[str, Any],
    evidence: Sequence[dict[str, Any]],
    score: float | None = None,
    relevance: float | None = None,
    match: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "kind": "framework",
        "id": f"framework:{project_root}",
        "title": framework,
        "project_root": project_root,
        "framework": framework,
        "score": score,
        "relevance": relevance,
        "data": {
            "framework": payload.get("framework"),
            "routing_style": payload.get("routing_style"),
            "confidence": payload.get("confidence"),
            "signals": list(payload.get("signals") or []),
            "root": payload.get("root"),
            "package_name": payload.get("package_name"),
            "match": dict(match) if match is not None else None,
        },
        "evidence": dedupe_evidence(evidence),
    }


def gap_result(
    *,
    project_root: str,
    framework: str,
    message: str,
    source_file: str | None,
    source_line: int | None,
    confidence: str,
    evidence: Sequence[dict[str, Any]],
    score: float | None = None,
    relevance: float | None = None,
    match: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "kind": "gap",
        "id": f"gap:{project_root}:{source_file or '-'}:{source_line or 0}",
        "title": message,
        "project_root": project_root,
        "framework": framework,
        "score": score,
        "relevance": relevance,
        "data": {
            "message": message,
            "source_file": source_file,
            "source_line": source_line,
            "confidence": confidence,
            "match": dict(match) if match is not None else None,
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
    document_count: int | None = None,
    documents_truncated: bool | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "framework": framework,
        "root": root,
        "entries_considered": entries_considered,
        "total_entries": total_entries,
        "entry_routes": list(entry_routes),
        "truncated": truncated,
    }
    if document_count is not None:
        payload["document_count"] = document_count
    if documents_truncated is not None:
        payload["documents_truncated"] = documents_truncated
    return payload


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
    target_resolution: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "kind": "funnel",
        "subject": dict(subject),
        "project_roots": sorted(project_roots),
        "path_count": path_count,
        "paths_available": paths_available,
        "confidence": confidence,
        "truncated": truncated,
        "depth_limited": depth_limited,
    }
    if target_resolution is not None:
        payload["target_resolution"] = dict(target_resolution)
    return payload


def locate_answer(
    *,
    query_kinds: Sequence[str],
    top_k: int,
    per_kind: bool,
    result_count: int,
    truncated: bool,
) -> dict[str, Any]:
    return {
        "kind": "locate",
        "query_kinds": list(query_kinds),
        "top_k": top_k,
        "per_kind": per_kind,
        "result_count": result_count,
        "truncated": truncated,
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
    """Score-desc when retrieval participated, otherwise the frozen Wave 1 key.

    Exact-target funnel answers keep ``score: null`` and their original ordering,
    so the Wave 1 golden does not drift.
    """
    rows = list(results)
    if any(row.get("score") is not None for row in rows):
        return sorted(
            rows,
            key=lambda row: (
                -(row.get("score") or 0.0),
                row.get("kind") or "",
                row.get("project_root") or "",
                row.get("title") or "",
                row.get("id") or "",
            ),
        )
    return sorted(
        rows,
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
    backend: str,
    model: Mapping[str, Any] | None,
    semantic_search: tuple[str, str | None],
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
        "backend": backend,
        "model": dict(model) if model is not None else None,
        "intent": intent,
        "intent_confidence": intent_confidence,
        "filters": dict(filters),
        "projects": sorted(projects, key=lambda row: row["root"]),
        "counts": counts_by_kind(ordered_results),
        "answer": answer_payload,
        "capabilities": capability_rows(
            intent,
            semantic_search=semantic_search,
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
