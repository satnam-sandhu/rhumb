"""Turn route+nav edges into concrete journey path sequences.

Framework-agnostic: every plugin returns ``JourneyGraph``; this module
only consumes routes/edges/journeys — no per-framework branches.

JSON envelope (CLI / ``extract_end_routes``)::

    {
      "projects": [
        {
          "framework": "tanstack-router",
          "root": "my-app",
          "ends": {
            "/checkout": [["/search", "/cart", "/checkout"]]
          },
          "gaps": [
            {
              "message": "…",
              "source_file": "src/App.tsx",
              "source_line": 42,
              "confidence": "medium"
            }
          ]
        }
      ]
    }
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Sequence

from rhumb.journeys.types import (
    JourneyGap,
    JourneyGraph,
    JourneyPath,
    NavEdge,
    RouteNode,
)

# JSON-ready: end route → list of step lists that terminate there
EndRouteMap = dict[str, list[list[str]]]

# A transition key: (from route, to route).
Transition = tuple[str, str]


@dataclass(frozen=True)
class GraphIndex:
    """Per-graph lookup tables, built once and reused across entries.

    ``all_entries`` enumeration runs one DFS per entry over the same graph.
    Building the edge index once keeps that loop in the enumeration layer
    instead of re-walking every ``NavEdge`` per entry.
    """

    route_paths: frozenset[str]
    """Routes usable as an enumeration start (wildcards excluded)."""

    known: frozenset[str]
    """Every declared route path, wildcards included (used to reject dead edges)."""

    explicit_edges: Mapping[Transition, tuple[NavEdge, ...]]
    """Edges with a concrete ``from_path``, keyed by transition."""

    shared_edges: tuple[NavEdge, ...]
    """Edges with ``from_path is None`` (shared chrome); attributed to the start."""


@dataclass(frozen=True)
class Enumeration:
    """Result of one path enumeration, including what the caps cut off."""

    paths: tuple[JourneyPath, ...]
    clipped: bool = False
    """True only when the path cap stopped an exploration that had somewhere left to go."""

    depth_limited: bool = False
    """True when ``max_depth`` stopped an exploration that had an unvisited successor."""


def build_graph_index(graph: JourneyGraph) -> GraphIndex:
    """Index a graph's routes/edges for repeated adjacency lookups.

    Shared chrome (``from_path is None``) is attributed to whichever route the
    enumeration starts from; that is the existing product behaviour and it is
    decided per start, not per graph.
    """
    known = frozenset(route.url_path for route in graph.routes)
    route_paths = frozenset(
        route.url_path for route in graph.routes if not route.is_wildcard
    )

    explicit: dict[Transition, list[NavEdge]] = defaultdict(list)
    shared: list[NavEdge] = []

    for edge in graph.edges:
        if edge.to_path not in known:
            continue
        if edge.from_path is None:
            shared.append(edge)
            continue
        if edge.from_path not in known or edge.from_path == edge.to_path:
            continue
        explicit[(edge.from_path, edge.to_path)].append(edge)

    return GraphIndex(
        route_paths=route_paths,
        known=known,
        explicit_edges={
            key: tuple(sorted(value, key=_edge_sort_key))
            for key, value in explicit.items()
        },
        shared_edges=tuple(sorted(shared, key=_edge_sort_key)),
    )


def adjacency_with_evidence(
    index: GraphIndex,
    *,
    start: str,
) -> dict[Transition, tuple[NavEdge, ...]]:
    """Adjacency for one start route, keeping every edge that justifies a hop.

    A transition can be justified by more than one ``NavEdge`` (two Links, a
    Link plus a redirect). Callers get the whole set, not an arbitrary winner.
    """
    transitions: dict[Transition, list[NavEdge]] = {
        key: list(value) for key, value in index.explicit_edges.items()
    }

    if start in index.known:
        for edge in index.shared_edges:
            if start == edge.to_path:
                continue
            transitions.setdefault((start, edge.to_path), []).append(edge)

    return {
        key: tuple(sorted(value, key=_edge_sort_key))
        for key, value in transitions.items()
    }


def enumerate_paths(
    graph: JourneyGraph,
    *,
    start: str | None = None,
    max_depth: int = 5,
    max_paths: int = 40,
    index: GraphIndex | None = None,
) -> Enumeration:
    """Enumerate simple paths from a start route and report cap effects.

    Paths are ordered longest-first, then lexically, so ecommerce-style funnels
    surface ahead of shorter ones and output stays deterministic.
    """
    graph_index = index if index is not None else build_graph_index(graph)
    if not graph_index.route_paths:
        return Enumeration(paths=())

    start_path = start or default_start(graph.routes)
    if start_path not in graph_index.route_paths:
        return Enumeration(paths=())

    adj = _adjacency(graph_index, start_path)
    raw, clipped, depth_limited = _enumerate_simple_paths(
        adj,
        start_path,
        max_depth=max_depth,
        max_paths=max_paths,
    )
    raw.sort(key=lambda steps: (-len(steps), steps))
    return Enumeration(
        paths=tuple(JourneyPath(steps=steps) for steps in raw),
        clipped=clipped,
        depth_limited=depth_limited,
    )


def build_journeys(
    graph: JourneyGraph,
    *,
    start: str | None = None,
    max_depth: int = 5,
    max_paths: int = 40,
) -> tuple[JourneyPath, ...]:
    """Enumerate simple paths from a start route through expanded nav edges."""
    return enumerate_paths(
        graph,
        start=start,
        max_depth=max_depth,
        max_paths=max_paths,
    ).paths


def journeys_by_end(journeys: Iterable[JourneyPath]) -> EndRouteMap:
    """Group journey step lists by their terminal route.

    Pure transform — framework-independent. Same shape for React Router,
    TanStack, Expo, and future plugins.

    Returns
    -------
    dict[str, list[list[str]]]
        ``{ "/checkout": [["/search", …, "/checkout"], …], … }``
        Keys sorted; each destination's paths keep input order (deduped).
    """
    grouped: dict[str, list[list[str]]] = defaultdict(list)
    seen: dict[str, set[tuple[str, ...]]] = defaultdict(set)

    for journey in journeys:
        steps = tuple(journey.steps)
        if len(steps) < 2:
            continue
        end = steps[-1]
        if steps in seen[end]:
            continue
        seen[end].add(steps)
        grouped[end].append(list(steps))

    return {end: grouped[end] for end in sorted(grouped)}


def end_route_map(graph: JourneyGraph) -> EndRouteMap:
    """``journeys_by_end`` for one ``JourneyGraph`` (uses ``graph.journeys``)."""
    return journeys_by_end(graph.journeys)


def gaps_to_json(gaps: Iterable[JourneyGap]) -> list[dict[str, Any]]:
    """Serialize ``JourneyGap`` rows for JSON (stable keys)."""
    rows: list[dict[str, Any]] = []
    for gap in gaps:
        row: dict[str, Any] = {
            "message": gap.message,
            "confidence": gap.confidence.value,
        }
        if gap.source_file is not None:
            row["source_file"] = gap.source_file
        if gap.source_line is not None:
            row["source_line"] = gap.source_line
        rows.append(row)
    return rows


def project_payload(graph: JourneyGraph) -> dict[str, Any]:
    """One detected app: ends + gaps (+ framework/root)."""
    root = graph.project_root
    return {
        "framework": graph.framework,
        "root": root.name or str(root),
        "ends": end_route_map(graph),
        "gaps": gaps_to_json(graph.gaps),
    }


def serialize_end_routes(graphs: Sequence[JourneyGraph]) -> Mapping[str, object]:
    """JSON-ready envelope for one or many detected projects.

    Always::

        {"projects": [{"framework", "root", "ends", "gaps"}, …]}

    ``ends`` alone can look complete while extraction quietly missed
    links/routes — ``gaps`` carry that audit trail for API/CLI consumers.
    """
    return {"projects": [project_payload(graph) for graph in graphs]}


def default_start(routes: tuple[RouteNode, ...]) -> str:
    """The route zero-length journeys start from: ``/``, then an index, then any."""
    for route in routes:
        if route.url_path == "/":
            return route.url_path
    for route in routes:
        if route.is_index and not route.is_wildcard:
            return route.url_path
    for route in routes:
        if not route.is_wildcard:
            return route.url_path
    return "/"


def _adjacency(index: GraphIndex, start_path: str) -> dict[str, list[str]]:
    """Build from→[to…] including expansion of shared (from_path=None) edges."""
    adj: dict[str, set[str]] = defaultdict(set)
    for src, dst in adjacency_with_evidence(index, start=start_path):
        adj[src].add(dst)
    return {src: sorted(dests) for src, dests in adj.items()}


def _enumerate_simple_paths(
    adj: dict[str, list[str]],
    start: str,
    *,
    max_depth: int,
    max_paths: int,
) -> tuple[list[tuple[str, ...]], bool, bool]:
    """DFS with explicit cap accounting.

    Returns ``(paths, clipped, depth_limited)``. ``clipped`` is set only when the
    path cap actually suppressed an exploration (a successor existed and was not
    visited), so a run that lands exactly on ``max_paths`` with nothing left to
    explore is not misreported as truncated.
    """
    paths: list[tuple[str, ...]] = []
    flags = {"clipped": False, "depth_limited": False}

    def has_unvisited_successor(current: list[str]) -> bool:
        return any(nxt not in current for nxt in adj.get(current[-1], []))

    def dfs(current: list[str]) -> None:
        if len(current) >= 2:
            paths.append(tuple(current))
            if len(paths) >= max_paths:
                if has_unvisited_successor(current):
                    flags["clipped"] = True
                return
        if len(current) > max_depth:
            if has_unvisited_successor(current):
                flags["depth_limited"] = True
            return
        for nxt in adj.get(current[-1], []):
            if nxt in current:
                continue
            if len(paths) >= max_paths:
                flags["clipped"] = True
                return
            dfs(current + [nxt])

    dfs([start])
    return paths, flags["clipped"], flags["depth_limited"]


def _edge_sort_key(edge: NavEdge) -> tuple[str, int, str]:
    return (edge.source_file, edge.source_line, edge.kind)


def format_journey(path: JourneyPath) -> str:
    return " → ".join(path.steps)
