"""Funnel answers: entries, caps, evidence, and honest absence reporting.

The rules that matter here:

* Path enumeration is shared with ``--journey`` (``journeys.paths``); this module
  never re-implements DFS or adjacency semantics.
* A cap that cut the search is reported as truncation. An answer is never
  "there is no path" unless the search actually covered the space.
* Caps and ``top_k`` are per project, so monorepo results stay comparable.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from rhumb.analysis import run_prerequisites
from rhumb.events import EventScan, extract_events, link_events
from rhumb.framework import resolve_project_dir
from rhumb.journey import extract_journeys
from rhumb.journeys.paths import (
    GraphIndex,
    adjacency_with_evidence,
    build_graph_index,
    default_start,
    enumerate_paths,
)
from rhumb.journeys.registry import get_extractor
from rhumb.journeys.route_files import page_file_for_route
from rhumb.journeys.types import JourneyGraph, NavEdge, RouteNode
from rhumb.query import envelope as env
from rhumb.query.intent import (
    IMPLEMENTED_INTENTS,
    EventNames,
    ProjectRoutes,
    classify,
    normalize_target,
    resolve_event_target,
    resolve_target,
)

CONFIDENCE_ORDER = {"low": 0, "medium": 1, "high": 2}

SCOPES = ("default", "from", "all_entries")


@dataclass(frozen=True)
class Caps:
    top_k: int = 5
    max_depth: int = 5
    max_paths_per_entry: int = 40
    max_paths_total: int = 200
    max_entries: int = 50


@dataclass(frozen=True)
class EntryPlan:
    routes: tuple[str, ...]
    total: int
    considered: int
    truncated: bool


@dataclass(frozen=True)
class _ProjectModel:
    graph: JourneyGraph
    root: str
    index: GraphIndex
    routes_by_path: Mapping[str, RouteNode]


@dataclass(frozen=True)
class _ProjectFunnel:
    root: str
    framework: str
    route: RouteNode
    funnels: dict[str, Any]
    evidence: list[dict[str, Any]]
    truncated: bool
    depth_limited: bool
    paths_available: int
    path_count: int
    confidence: str
    reason: str | None
    plan: EntryPlan
    missing_evidence: bool = False


def query_funnel(
    path: str | Path,
    route: str | None = None,
    *,
    event: str | None = None,
    event_calls: Sequence[str] = (),
    scope: str = "all_entries",
    from_route: str | None = None,
    top_k: int = 5,
    max_depth: int = 5,
    max_paths_per_entry: int = 40,
    max_paths_total: int = 200,
    max_entries: int = 50,
) -> dict[str, Any]:
    """Answer "what leads to ``route`` (or ``event``)?".

    Exactly one of ``route`` / ``event`` is required; ``route`` stays positional
    so Wave 1 callers keep working. Returns the universal envelope. Raises
    ``ValueError`` only for invalid input (bad caps, unknown ``--from``, missing
    target), never for "no paths found".
    """
    if (route is None) == (event is None):
        raise ValueError("query_funnel needs exactly one of route= or event=")
    return _run(
        path=path,
        route=route,
        event=event,
        event_calls=_normalize_event_calls(event_calls),
        query=None,
        intent="funnel",
        intent_confidence=1.0,
        scope=scope,
        from_route=from_route,
        caps=Caps(
            top_k=top_k,
            max_depth=max_depth,
            max_paths_per_entry=max_paths_per_entry,
            max_paths_total=max_paths_total,
            max_entries=max_entries,
        ),
    )


def query_codebase(
    path: str | Path,
    query: str | None,
    *,
    scope: str = "all_entries",
    from_route: str | None = None,
    top_k: int = 5,
    max_depth: int = 5,
    max_paths_per_entry: int = 40,
    max_paths_total: int = 200,
    max_entries: int = 50,
    intent: str | None = None,
    route: str | None = None,
    event: str | None = None,
    event_calls: Sequence[str] = (),
) -> dict[str, Any]:
    """Resolve an intent + target from text, then answer it.

    ``route`` / ``event`` are explicit target overrides for the CLI; they do not
    add a second query grammar. Free text resolves a route token first, then an
    event name — a query with neither still returns an envelope carrying an
    ``event_not_found`` (or ``_incomplete``) row rather than raising.
    """
    resolution = classify(query, explicit_intent=intent, explicit_target=route)
    caps = Caps(
        top_k=top_k,
        max_depth=max_depth,
        max_paths_per_entry=max_paths_per_entry,
        max_paths_total=max_paths_total,
        max_entries=max_entries,
    )
    _validate(scope=scope, caps=caps)

    if resolution.intent not in IMPLEMENTED_INTENTS:
        return _unavailable_intent(
            path=path,
            query=query,
            intent=resolution.intent,
            intent_confidence=resolution.confidence,
            scope=scope,
            from_route=from_route,
            caps=caps,
        )

    if event is not None and route is not None:
        raise ValueError("pass --target ROUTE or --event NAME, not both")

    target_route = resolution.target
    target_event = event

    if target_route is None and target_event is None:
        if query is None:
            raise ValueError(
                "no route target found in the query; name a /route or pass --target ROUTE"
            )
        # No route token: treat the whole query as an event target. Resolution
        # stays exact/casefold/normalized, so "user paying" is an honest miss.
        target_event = query

    return _run(
        path=path,
        route=target_route if target_event is None else None,
        event=target_event,
        event_calls=_normalize_event_calls(event_calls),
        query=query,
        intent=resolution.intent,
        intent_confidence=resolution.confidence,
        scope=scope,
        from_route=from_route,
        caps=caps,
    )


def _normalize_event_calls(event_calls: Sequence[str]) -> tuple[str, ...]:
    """Sorted, de-duplicated custom callees; also what lands in ``filters``."""
    return tuple(sorted({call.strip() for call in event_calls if call.strip()}))


def _validate(*, scope: str, caps: Caps) -> None:
    if scope not in SCOPES:
        raise ValueError(f"unknown scope: {scope} (expected one of {', '.join(SCOPES)})")
    for name, value in (
        ("top_k", caps.top_k),
        ("max_depth", caps.max_depth),
        ("max_paths_per_entry", caps.max_paths_per_entry),
        ("max_paths_total", caps.max_paths_total),
        ("max_entries", caps.max_entries),
    ):
        if value < 1:
            raise ValueError(f"{name} must be >= 1 (got {value})")


def _run(
    *,
    path: str | Path,
    route: str | None,
    event: str | None = None,
    event_calls: Sequence[str] = (),
    query: str | None,
    intent: str,
    intent_confidence: float,
    scope: str,
    from_route: str | None,
    caps: Caps,
) -> dict[str, Any]:
    _validate(scope=scope, caps=caps)
    if scope == "from" and not from_route:
        raise ValueError("--scope from requires --from ROUTE")

    context = run_prerequisites(Path(path))
    scan_root = context.project_path
    graphs = extract_journeys(context, build_paths=False)

    models = [
        _ProjectModel(
            graph=graph,
            root=env.project_root_for(graph.project_root, scan_root),
            index=build_graph_index(graph),
            routes_by_path={route_node.url_path: route_node for route_node in graph.routes},
        )
        for graph in graphs
    ]

    target = normalize_target(route) if route is not None else None
    entry_from = normalize_target(from_route) if from_route else None

    if scope == "from" and entry_from is not None:
        known = {route_path for model in models for route_path in model.index.route_paths}
        if entry_from not in known:
            raise ValueError(f"route not in any project route table: {entry_from}")

    plans = [_entry_plan(model, scope, entry_from, caps.max_entries) for model in models]

    unresolved: list[dict[str, Any]] = []
    for detection in context.projects:
        if get_extractor(detection.framework) is not None:
            continue
        project_root = env.project_root_for(
            resolve_project_dir(scan_root, detection.root), scan_root
        )
        unresolved.append(
            env.unresolved_row(
                kind="framework_not_registered",
                project_root=project_root,
                message=(
                    f"framework not registered: {detection.framework}; "
                    "no routes extracted for this project"
                ),
            )
        )

    gaps = [
        {
            "project_root": model.root,
            **gap_row,
        }
        for model in models
        for gap_row in _gaps_for(model.graph)
    ]

    if event is not None:
        return _event_envelope(
            context=context,
            models=models,
            plans=plans,
            gaps=gaps,
            unresolved=unresolved,
            scan_root=scan_root,
            event=event,
            event_calls=event_calls,
            query=query,
            intent=intent,
            intent_confidence=intent_confidence,
            scope=scope,
            from_route=entry_from,
            caps=caps,
        )

    if target is None:
        raise ValueError("no route target found; pass route= or event=")

    resolution = resolve_target(
        target,
        [ProjectRoutes(model.root, model.graph.routes) for model in models],
    )

    results: list[dict[str, Any]] = []
    project_funnels: list[tuple[_ProjectModel, _ProjectFunnel]] = []

    plan_by_root = {model.root: plan for model, plan in zip(models, plans)}

    for ambiguous in resolution.ambiguous:
        unresolved.append(
            env.unresolved_row(
                kind="ambiguous_target",
                project_root=ambiguous.project_root,
                message=(
                    f"target {target} is ambiguous in this project; "
                    "candidates: " + ", ".join(ambiguous.candidates)
                ),
                candidates=ambiguous.candidates,
            )
        )

    for match in resolution.matches:
        model = next(item for item in models if item.root == match.project_root)
        plan = plan_by_root[model.root]
        funnel = _funnel_for_route(model=model, route=match.route, plan=plan, caps=caps)
        project_funnels.append((model, funnel))
        page_file, _ = page_file_for_route(match.route, model.graph.project_root)
        results.append(
            env.route_result(
                route=funnel.route,
                project_root=model.root,
                framework=model.graph.framework,
                funnels=funnel.funnels,
                truncated=funnel.truncated,
                depth_limited=funnel.depth_limited,
                paths_available=funnel.paths_available,
                evidence=funnel.evidence,
                page_file=page_file,
            )
        )
        unresolved.extend(_unresolved_for(funnel=funnel, plan=plan, caps=caps))

    if not resolution.matches and not resolution.ambiguous:
        unresolved.append(
            env.unresolved_row(
                kind="target_not_found",
                project_root=None,
                message=f"route not in any project route table: {target}",
            )
        )

    answer_payload = _answer_payload(target, project_funnels) if project_funnels else None

    projects = [
        env.project_block(
            framework=model.graph.framework,
            root=model.root,
            entries_considered=plan.considered,
            total_entries=plan.total,
            entry_routes=plan.routes,
            truncated=plan.truncated,
        )
        for model, plan in zip(models, plans)
    ]

    return env.envelope(
        query=query,
        intent=intent,
        intent_confidence=intent_confidence,
        filters=env.filters_payload(
            scope=scope,
            from_route=entry_from,
            top_k=caps.top_k,
            max_depth=caps.max_depth,
            max_paths_per_entry=caps.max_paths_per_entry,
            max_paths_total=caps.max_paths_total,
            max_entries=caps.max_entries,
        ),
        projects=projects,
        answer_payload=answer_payload,
        results=results,
        unresolved=unresolved,
        gaps=gaps,
        journey_graph_status="used" if models else "unavailable",
        journey_graph_reason=(
            None
            if models
            else "no registered framework extractor produced a graph"
        ),
    )


def _event_envelope(
    *,
    context,
    models: Sequence[_ProjectModel],
    plans: Sequence[EntryPlan],
    gaps: Sequence[dict[str, Any]],
    unresolved: list[dict[str, Any]],
    scan_root: Path,
    event: str,
    event_calls: Sequence[str],
    query: str | None,
    intent: str,
    intent_confidence: float,
    scope: str,
    from_route: str | None,
    caps: Caps,
) -> dict[str, Any]:
    """Answer a funnel question whose target is an analytics event."""
    scan: EventScan = extract_events(context, event_calls=event_calls)
    plan_by_root = {model.root: plan for model, plan in zip(models, plans)}
    model_by_root = {model.root: model for model in models}
    index_by_root = {
        env.project_root_for(index.project_root, scan_root): index
        for index in scan.indexes
    }

    resolution = resolve_event_target(
        event,
        [
            EventNames(
                project=model.root,
                names=(
                    index_by_root[model.root].names()
                    if model.root in index_by_root
                    else ()
                ),
            )
            for model in models
        ],
    )

    results: list[dict[str, Any]] = []
    answered: list[tuple[str, str, list[str], int, int, str, bool, bool]] = []

    for ambiguous in resolution.ambiguous:
        unresolved.append(
            env.unresolved_row(
                kind="ambiguous_target",
                project_root=ambiguous.project,
                message=(
                    f"event {event} is ambiguous in this project; "
                    "candidates: " + ", ".join(ambiguous.candidates)
                ),
                candidates=ambiguous.candidates,
            )
        )

    for match in resolution.matches:
        model = model_by_root[match.project]
        index = index_by_root.get(match.project)
        if index is None:
            continue
        plan = plan_by_root[match.project]
        records = index.by_name(match.name)
        if not records:
            continue

        links = link_events(index, model.graph).get((index.project_root, match.name), ())
        if not links:
            unresolved.append(
                env.unresolved_row(
                    kind="event_unlinked",
                    project_root=match.project,
                    message=(
                        f"event {match.name} resolves at "
                        f"{records[0].source_file}:{records[0].source_line} but no route "
                        "is linked to its file; journey paths were not computed. "
                        "Cross-package linking is out of scope."
                    ),
                    source_file=records[0].source_file,
                    source_line=records[0].source_line,
                )
            )

        funnels: dict[str, Any] = {}
        evidence: list[dict[str, Any]] = []
        path_count = 0
        paths_available = 0
        truncated = False
        depth_limited = False
        confidences: list[str] = []

        for link in links:
            route_node = model.routes_by_path.get(link.route)
            if route_node is None:
                continue
            funnel = _funnel_for_route(model=model, route=route_node, plan=plan, caps=caps)
            funnels[link.route] = funnel.funnels.get(link.route, [])
            evidence.extend(funnel.evidence)
            path_count += funnel.path_count
            paths_available += funnel.paths_available
            truncated = truncated or funnel.truncated
            depth_limited = depth_limited or funnel.depth_limited
            confidences.append(funnel.confidence)
            for row in _unresolved_for(funnel=funnel, plan=plan, caps=caps):
                row["message"] = f"{row['message']} (route {link.route})"
                unresolved.append(row)
            evidence.append(
                env.evidence_row(
                    source_file=records[0].source_file,
                    source_line=records[0].source_line,
                    method=f"event_link:{link.method}",
                    confidence=link.confidence.value,
                    analyzer=env.ANALYZER_EVENT_GRAPH,
                )
            )

        call_sites = [
            {
                "source_file": record.source_file,
                "source_line": record.source_line,
                "callee": record.callee,
                "detector": record.detector,
            }
            for record in records
        ]
        for record in records:
            evidence.append(
                env.evidence_row(
                    source_file=record.source_file,
                    source_line=record.source_line,
                    method=f"event_capture:{record.detector}",
                    confidence=record.confidence.value,
                    analyzer=env.ANALYZER_EVENT_GRAPH,
                )
            )

        results.append(
            env.event_result(
                name=match.name,
                project_root=match.project,
                framework=model.graph.framework,
                call_sites=call_sites,
                links=[
                    {
                        "route": link.route,
                        "method": link.method,
                        "confidence": link.confidence.value,
                    }
                    for link in links
                ],
                funnels=funnels,
                truncated=truncated,
                depth_limited=depth_limited,
                paths_available=paths_available,
                evidence=evidence,
            )
        )
        answered.append(
            (
                match.project,
                match.name,
                [link.route for link in links],
                path_count,
                paths_available,
                _weakest(confidences or ["low"]),
                truncated,
                depth_limited,
            )
        )

    _coverage_rows(
        scan,
        unresolved,
        {index.project_root: root for root, index in index_by_root.items()},
    )

    if not resolution.matches and not resolution.ambiguous:
        unresolved.append(_event_not_found_row(scan, event))

    answer_payload = None
    if answered:
        total_paths = sum(item[3] for item in answered)
        total_available = sum(item[4] for item in answered)
        first_project, first_name, first_links = answered[0][:3]
        answer_payload = env.answer(
            subject=env.event_subject(first_name, first_project, first_links),
            project_roots=[item[0] for item in answered],
            path_count=total_paths,
            paths_available=total_available,
            confidence=_weakest([item[5] for item in answered]),
            truncated=any(item[6] for item in answered),
            depth_limited=any(item[7] for item in answered),
        )

    projects = [
        env.project_block(
            framework=model.graph.framework,
            root=model.root,
            entries_considered=plan.considered,
            total_entries=plan.total,
            entry_routes=plan.routes,
            truncated=plan.truncated,
        )
        for model, plan in zip(models, plans)
    ]

    return env.envelope(
        query=query,
        intent=intent,
        intent_confidence=intent_confidence,
        filters=env.filters_payload(
            scope=scope,
            from_route=from_route,
            top_k=caps.top_k,
            max_depth=caps.max_depth,
            max_paths_per_entry=caps.max_paths_per_entry,
            max_paths_total=caps.max_paths_total,
            max_entries=caps.max_entries,
            event_calls=event_calls,
        ),
        projects=projects,
        answer_payload=answer_payload,
        results=results,
        unresolved=unresolved,
        gaps=gaps,
        journey_graph_status="used" if models else "unavailable",
        journey_graph_reason=(
            None if models else "no registered framework extractor produced a graph"
        ),
        event_graph_status="used",
        event_graph_reason=None,
        extra_required=("event_graph",),
    )


def _coverage_rows(
    scan: EventScan,
    unresolved: list[dict[str, Any]],
    root_by_path: Mapping[Path, str],
) -> None:
    """Disclose scan gaps once per project, so no answer hides lost coverage."""
    for index in scan.indexes:
        reasons = index.coverage.reasons()
        if not reasons:
            continue
        detail = ", ".join(f"{count} {reason}" for reason, count in reasons.items())
        unresolved.append(
            env.unresolved_row(
                kind="event_scan_incomplete",
                project_root=root_by_path.get(index.project_root),
                message=(
                    f"event scan coverage is incomplete ({detail}); "
                    "an absent event name is not proof of absence"
                ),
            )
        )
    if scan.unassigned_files:
        unresolved.append(
            env.unresolved_row(
                kind="unassigned",
                project_root=None,
                message=(
                    f"{len(scan.unassigned_files)} source file(s) are outside every "
                    "detected project and were not scanned for events"
                ),
            )
        )


def _event_not_found_row(scan: EventScan, event: str) -> dict[str, Any]:
    if scan.complete:
        return env.unresolved_row(
            kind="event_not_found",
            project_root=None,
            message=f"no statically resolvable event named {event} in any project",
        )
    return env.unresolved_row(
        kind="event_not_found_incomplete",
        project_root=None,
        message=(
            f"no statically resolvable event named {event}; "
            "the event scan was incomplete, so absence is unproven"
        ),
    )


def _unavailable_intent(
    *,
    path: str | Path,
    query: str | None,
    intent: str,
    intent_confidence: float,
    scope: str,
    from_route: str | None,
    caps: Caps,
) -> dict[str, Any]:
    """An unimplemented intent still returns a truthful envelope."""
    context = run_prerequisites(Path(path))
    scan_root = context.project_path

    requirement = env.INTENT_CAPABILITIES.get(intent, ())
    capability = requirement[0] if requirement else "unknown"
    wave = env.CAPABILITY_WAVES.get(capability)
    reason = f"introduced in Wave {wave}" if wave else "not available"

    projects = [
        env.project_block(
            framework=detection.framework,
            root=env.project_root_for(
                resolve_project_dir(scan_root, detection.root), scan_root
            ),
            entries_considered=0,
            total_entries=0,
            entry_routes=[],
            truncated=False,
        )
        for detection in context.projects
    ]

    return env.envelope(
        query=query,
        intent=intent,
        intent_confidence=intent_confidence,
        filters=env.filters_payload(
            scope=scope,
            from_route=normalize_target(from_route) if from_route else None,
            top_k=caps.top_k,
            max_depth=caps.max_depth,
            max_paths_per_entry=caps.max_paths_per_entry,
            max_paths_total=caps.max_paths_total,
            max_entries=caps.max_entries,
        ),
        projects=projects,
        answer_payload=None,
        results=[],
        unresolved=[
            env.unresolved_row(
                kind="capability",
                project_root=None,
                message=(
                    f"intent '{intent}' is not available in this build; "
                    f"requires {capability} ({reason})"
                ),
            )
        ],
        gaps=[],
        journey_graph_status="skipped",
        journey_graph_reason=f"intent '{intent}' is not implemented in this build",
    )


def _entry_plan(
    model: _ProjectModel,
    scope: str,
    from_route: str | None,
    max_entries: int,
) -> EntryPlan:
    if scope == "from":
        if from_route is None:
            raise ValueError("--scope from requires --from ROUTE")
        present = from_route in model.index.route_paths
        return EntryPlan(
            routes=(from_route,) if present else (),
            total=1,
            considered=1 if present else 0,
            truncated=False,
        )

    if scope == "default":
        start = default_start(model.graph.routes)
        present = start in model.index.route_paths
        return EntryPlan(
            routes=(start,) if present else (),
            total=1,
            considered=1 if present else 0,
            truncated=False,
        )

    inbound = {
        edge.to_path for edge in model.graph.edges if edge.from_path is not None
    }
    entries = sorted(
        {
            route.url_path
            for route in model.graph.routes
            if not route.is_wildcard
            and (
                route.is_index
                or route.url_path == "/"
                or route.url_path not in inbound
            )
        }
    )
    considered = entries[:max_entries]
    return EntryPlan(
        routes=tuple(considered),
        total=len(entries),
        considered=len(considered),
        truncated=len(entries) > max_entries,
    )


def _funnel_for_route(
    *,
    model: _ProjectModel,
    route: RouteNode,
    plan: EntryPlan,
    caps: Caps,
) -> _ProjectFunnel:
    target_path = route.url_path
    routes_by_path = model.routes_by_path

    rows: dict[tuple[str, ...], dict[str, Any]] = {}
    evidence: list[dict[str, Any]] = []
    used_entries: set[str] = set()
    clipped_any = False
    depth_limited_any = False
    missing_evidence = False

    for entry in plan.routes:
        enumeration = enumerate_paths(
            model.graph,
            start=entry,
            max_depth=caps.max_depth,
            max_paths=caps.max_paths_per_entry,
            index=model.index,
        )
        clipped_any = clipped_any or enumeration.clipped
        depth_limited_any = depth_limited_any or enumeration.depth_limited
        if not enumeration.paths:
            continue

        adjacency = adjacency_with_evidence(model.index, start=entry)
        entry_route = routes_by_path[entry]

        for path in enumeration.paths:
            if path.steps[-1] != target_path:
                continue
            if path.steps in rows:
                continue
            path_object, path_evidence, path_missing = _path_object(
                steps=path.steps,
                adjacency=adjacency,
                entry_route=entry_route,
                target_route=route,
            )
            rows[path.steps] = path_object
            evidence.extend(path_evidence)
            used_entries.add(entry)
            missing_evidence = missing_evidence or path_missing

    ordered = sorted(rows.values(), key=lambda item: (-len(item["steps"]), item["steps"]))
    total_cap_hit = len(ordered) > caps.max_paths_total
    available = ordered[: caps.max_paths_total]
    returned = available[: caps.top_k]

    truncated = plan.truncated or clipped_any or total_cap_hit
    depth_limited = depth_limited_any

    confidence = (
        _weakest([item["confidence"] for item in returned]) if returned else "low"
    )

    reason = None
    if not returned:
        reason = _absence_reason(
            model=model,
            route=route,
            plan=plan,
            clipped=clipped_any,
            depth_limited=depth_limited_any,
        )

    evidence_rows = list(evidence)
    evidence_rows.append(env.route_definition_evidence(route))
    for entry in sorted(used_entries):
        entry_route = routes_by_path.get(entry)
        if entry_route is not None:
            evidence_rows.append(env.route_definition_evidence(entry_route))

    return _ProjectFunnel(
        root=model.root,
        framework=model.graph.framework,
        route=route,
        funnels={target_path: returned},
        evidence=evidence_rows,
        truncated=truncated,
        depth_limited=depth_limited,
        paths_available=len(available),
        path_count=len(returned),
        confidence=confidence,
        reason=reason,
        plan=plan,
        missing_evidence=missing_evidence,
    )


def _path_object(
    *,
    steps: tuple[str, ...],
    adjacency: Mapping[tuple[str, str], tuple[NavEdge, ...]],
    entry_route: RouteNode,
    target_route: RouteNode,
) -> tuple[dict[str, Any], list[dict[str, Any]], bool]:
    edges: list[dict[str, Any]] = []
    evidence: list[dict[str, Any]] = []
    confidences = [entry_route.confidence.value, target_route.confidence.value]
    missing = False

    for source, destination in zip(steps, steps[1:]):
        candidates = adjacency.get((source, destination), ())
        if not candidates:
            missing = True
            confidences.append("low")
            edges.append(
                {
                    "from": source,
                    "to": destination,
                    "confidence": "low",
                    "shared_chrome": False,
                    "evidence": [],
                }
            )
            continue

        edge_rows = [
            {
                "source_file": candidate.source_file,
                "source_line": candidate.source_line,
                "kind": candidate.kind,
                "confidence": candidate.confidence.value,
            }
            for candidate in candidates
        ]
        transition_confidence = _weakest(
            [candidate.confidence.value for candidate in candidates]
        )
        confidences.append(transition_confidence)
        edges.append(
            {
                "from": source,
                "to": destination,
                "confidence": transition_confidence,
                "shared_chrome": any(
                    candidate.from_path is None for candidate in candidates
                ),
                "evidence": edge_rows,
            }
        )
        evidence.extend(
            env.evidence_row(
                source_file=candidate.source_file,
                source_line=candidate.source_line,
                method=f"nav_edge:{candidate.kind}",
                confidence=candidate.confidence.value,
            )
            for candidate in candidates
        )

    path_object = {
        "steps": list(steps),
        "confidence": _weakest(confidences),
        "edges": edges,
        "entry": _route_reference(entry_route),
        "target": _route_reference(target_route),
    }
    return path_object, evidence, missing


def _route_reference(route: RouteNode) -> dict[str, Any]:
    return {
        "route": route.url_path,
        "source_file": route.source_file,
        "source_line": route.source_line,
        "confidence": route.confidence.value,
    }


def _absence_reason(
    *,
    model: _ProjectModel,
    route: RouteNode,
    plan: EntryPlan,
    clipped: bool,
    depth_limited: bool,
) -> str:
    has_inbound = any(edge.to_path == route.url_path for edge in model.graph.edges)
    if not has_inbound:
        return "no_inbound_edges"
    if plan.truncated:
        return "entries_truncated"
    if clipped:
        return "enumeration_truncated"
    if depth_limited:
        return "no_path_within_max_depth"
    return "no_path_in_graph"


def _absence_message(reason: str, funnel: _ProjectFunnel, caps: Caps) -> str:
    target = funnel.route.url_path
    if reason == "no_inbound_edges":
        return f"no inbound navigation edge targets {target}"
    if reason == "entries_truncated":
        return (
            f"checked {funnel.plan.considered} of {funnel.plan.total} entry routes; "
            "absence is unproven"
        )
    if reason == "enumeration_truncated":
        return (
            f"path enumeration hit its per-entry cap while searching {target}; "
            "absence is unproven"
        )
    if reason == "no_path_within_max_depth":
        return f"no funnel paths within max_depth={caps.max_depth}"
    return f"no inbound journey path reaches {target} in the extracted graph"


def _unresolved_for(
    *,
    funnel: _ProjectFunnel,
    plan: EntryPlan,
    caps: Caps,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if funnel.reason is not None:
        rows.append(
            env.unresolved_row(
                kind=funnel.reason,
                project_root=funnel.root,
                message=_absence_message(funnel.reason, funnel, caps),
                max_depth=(
                    caps.max_depth
                    if funnel.reason == "no_path_within_max_depth"
                    else None
                ),
                candidates=None,
            )
        )
        return rows

    # Paths were found, but the search may still have been incomplete: say so.
    if plan.truncated:
        rows.append(
            env.unresolved_row(
                kind="entries_truncated",
                project_root=funnel.root,
                message=(
                    f"checked {plan.considered} of {plan.total} entry routes; "
                    "more paths may exist"
                ),
            )
        )
    if funnel.missing_evidence:
        rows.append(
            env.unresolved_row(
                kind="missing_edge_evidence",
                project_root=funnel.root,
                message=(
                    "a path step has no candidate navigation edge; "
                    "treat that hop's evidence as inferred"
                ),
            )
        )
    return rows


def _answer_payload(
    target: str,
    project_funnels: Sequence[tuple[_ProjectModel, _ProjectFunnel]],
) -> dict[str, Any]:
    path_count = sum(funnel.path_count for _, funnel in project_funnels)
    paths_available = sum(funnel.paths_available for _, funnel in project_funnels)
    confidence = _weakest([funnel.confidence for _, funnel in project_funnels])
    return env.answer(
        subject=env.route_subject(target),
        project_roots=[model.root for model, _ in project_funnels],
        path_count=path_count,
        paths_available=paths_available,
        confidence=confidence,
        truncated=any(funnel.truncated for _, funnel in project_funnels),
        depth_limited=any(funnel.depth_limited for _, funnel in project_funnels),
    )


def _gaps_for(graph: JourneyGraph) -> Iterable[dict[str, Any]]:
    for gap in graph.gaps:
        row: dict[str, Any] = {
            "message": gap.message,
            "confidence": gap.confidence.value,
        }
        if gap.source_file is not None:
            row["source_file"] = gap.source_file
        if gap.source_line is not None:
            row["source_line"] = gap.source_line
        yield row


def _weakest(confidences: Iterable[str]) -> str:
    values = list(confidences)
    if not values:
        return "low"
    return min(values, key=lambda value: CONFIDENCE_ORDER.get(value, 0))
