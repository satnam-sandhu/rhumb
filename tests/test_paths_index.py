"""GraphIndex / adjacency evidence / cap accounting for path enumeration.

These tests pin the seam Wave 1 relies on: one edge index per graph, adjacency
that keeps every justifying edge, and cap flags that never overclaim.
"""

from __future__ import annotations

from pathlib import Path

from rhumb.journeys.paths import (
    GraphIndex,
    adjacency_with_evidence,
    build_graph_index,
    build_journeys,
    enumerate_paths,
)
from rhumb.journeys.types import Confidence, JourneyGraph, NavEdge, RouteNode, RouteSource


def _route(path: str) -> RouteNode:
    return RouteNode(
        url_path=path,
        component=f"{path.strip('/') or 'index'}.tsx",
        source_file="src/App.tsx",
        source_line=1,
        is_wildcard=path == "*",
        source=RouteSource.CONFIG_AST,
    )


def _edge(
    src: str | None,
    dst: str,
    *,
    line: int = 1,
    kind: str = "link",
    confidence: Confidence = Confidence.HIGH,
) -> NavEdge:
    return NavEdge(
        from_path=src,
        to_path=dst,
        source_file=f"src/{dst.strip('/') or 'index'}.tsx",
        source_line=line,
        kind=kind,
        confidence=confidence,
    )


def _graph(paths: list[str], edges: list[NavEdge]) -> JourneyGraph:
    return JourneyGraph(
        framework="react-router",
        project_root=Path("."),
        routes=tuple(_route(path) for path in paths),
        edges=tuple(edges),
    )


def test_enumerate_paths_matches_build_journeys() -> None:
    graph = _graph(
        ["/", "/cart", "/checkout"],
        [_edge("/", "/cart"), _edge("/cart", "/checkout"), _edge("/checkout", "/")],
    )

    enumeration = enumerate_paths(graph)
    journeys = build_journeys(graph)

    assert enumeration.paths == journeys
    assert [path.steps for path in journeys] == [
        ("/", "/cart", "/checkout"),
        ("/", "/cart"),
    ]


def test_other_start_route_enumerates_from_that_route() -> None:
    graph = _graph(
        ["/", "/cart", "/checkout"],
        [_edge("/", "/cart"), _edge("/cart", "/checkout")],
    )

    journeys = build_journeys(graph, start="/cart")

    assert [path.steps for path in journeys] == [("/cart", "/checkout")]


def test_index_reuse_does_not_change_results() -> None:
    graph = _graph(["/", "/a", "/b"], [_edge("/", "/a"), _edge("/a", "/b")])
    index = build_graph_index(graph)

    assert isinstance(index, GraphIndex)
    assert enumerate_paths(graph, index=index).paths == enumerate_paths(graph).paths


def test_evidence_covers_every_transition_once() -> None:
    graph = _graph(
        ["/", "/cart", "/checkout"],
        [_edge("/", "/cart"), _edge("/cart", "/checkout")],
    )
    index = build_graph_index(graph)

    evidence = adjacency_with_evidence(index, start="/")

    assert set(evidence) == {("/", "/cart"), ("/cart", "/checkout")}
    assert all(len(rows) == 1 for rows in evidence.values())


def test_evidence_keeps_all_candidate_edges_sorted() -> None:
    graph = _graph(
        ["/", "/cart"],
        [
            _edge("/", "/cart", line=20, kind="nav_config"),
            _edge("/", "/cart", line=10, kind="link"),
        ],
    )
    evidence = adjacency_with_evidence(build_graph_index(graph), start="/")

    rows = evidence[("/", "/cart")]
    assert [(row.kind, row.source_line) for row in rows] == [
        ("link", 10),
        ("nav_config", 20),
    ]


def test_shared_edge_attributes_to_the_start_route() -> None:
    graph = _graph(["/", "/profile"], [_edge(None, "/profile")])

    evidence = adjacency_with_evidence(build_graph_index(graph), start="/")

    assert set(evidence) == {("/", "/profile")}


def test_shared_edge_self_target_is_dropped() -> None:
    graph = _graph(["/", "/profile"], [_edge(None, "/")])

    evidence = adjacency_with_evidence(build_graph_index(graph), start="/")

    assert evidence == {}


def test_edges_to_unknown_routes_are_dropped() -> None:
    graph = _graph(["/", "/cart"], [_edge("/", "/legacy")])

    assert adjacency_with_evidence(build_graph_index(graph), start="/") == {}


def test_wildcard_route_is_known_but_not_a_valid_start() -> None:
    graph = _graph(["*", "/", "/cart"], [_edge("/", "/cart")])
    index = build_graph_index(graph)

    assert "*" in index.known
    assert "*" not in index.route_paths
    assert enumerate_paths(graph, start="*").paths == ()


def test_clipped_is_false_when_cap_lands_exactly_and_nothing_is_left() -> None:
    """Two real paths, cap of two, no unexplored successor: not truncated."""
    graph = _graph(["/a", "/b", "/c"], [_edge("/a", "/b"), _edge("/b", "/c")])

    enumeration = enumerate_paths(graph, start="/a", max_paths=2)

    assert [path.steps for path in enumeration.paths] == [
        ("/a", "/b", "/c"),
        ("/a", "/b"),
    ]
    assert enumeration.clipped is False


def test_clipped_is_true_when_a_sibling_branch_was_suppressed() -> None:
    graph = _graph(["/a", "/b", "/c"], [_edge("/a", "/b"), _edge("/a", "/c")])

    enumeration = enumerate_paths(graph, start="/a", max_paths=1)

    assert len(enumeration.paths) == 1
    assert enumeration.clipped is True


def test_clipped_is_false_on_a_single_branch_with_one_path() -> None:
    """Regression: a lone child must not be mistaken for an unvisited sibling."""
    graph = _graph(["/a", "/b"], [_edge("/a", "/b")])

    enumeration = enumerate_paths(graph, start="/a", max_paths=1)

    assert len(enumeration.paths) == 1
    assert enumeration.clipped is False


def test_depth_limited_flags_a_cut_search_with_successors_remaining() -> None:
    graph = _graph(
        ["/a", "/b", "/c", "/d"],
        [_edge("/a", "/b"), _edge("/b", "/c"), _edge("/c", "/d")],
    )

    enumeration = enumerate_paths(graph, start="/a", max_depth=2)

    assert enumeration.depth_limited is True
    assert enumeration.clipped is False
    # max_depth counts edges, so a bounded run still yields max_depth + 1 steps.
    assert max(len(path.steps) for path in enumeration.paths) == 3


def test_small_graph_is_neither_clipped_nor_depth_limited() -> None:
    graph = _graph(["/", "/cart"], [_edge("/", "/cart")])

    enumeration = enumerate_paths(graph)

    assert enumeration.clipped is False
    assert enumeration.depth_limited is False
