"""Wave 1 funnel behaviour: scopes, caps, absence reasons, evidence, monorepos."""

from __future__ import annotations


from pathlib import Path
from typing import Sequence

import pytest

from rhumb.analysis import AnalysisContext
from rhumb.framework import FrameworkDetection
from rhumb.journeys.types import Confidence, JourneyGraph, NavEdge, RouteNode, RouteSource
from rhumb.query import funnels
from tests.app_fixtures import FIXTURES


def _route(
    path: str,
    *,
    line: int = 1,
    is_index: bool = False,
    layout: str | None = None,
    confidence: Confidence = Confidence.HIGH,
) -> RouteNode:
    return RouteNode(
        url_path=path,
        component=path.strip("/") or "index",
        source_file="src/App.tsx",
        source_line=line,
        is_index=is_index,
        is_wildcard=path == "*",
        layout=layout,
        confidence=confidence,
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


def _graph(
    base: Path,
    routes: Sequence[RouteNode],
    edges: Sequence[NavEdge],
    *,
    framework: str = "react-router",
    subdir: str | None = None,
) -> JourneyGraph:
    root = base / "app" if subdir is None else base / "app" / subdir
    return JourneyGraph(
        framework=framework,
        project_root=root,
        routes=tuple(routes),
        edges=tuple(edges),
    )


def _run(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    graphs: Sequence[JourneyGraph],
    route: str,
    **kwargs,
) -> dict:
    base = tmp_path / "app"
    base.mkdir(parents=True, exist_ok=True)
    context = AnalysisContext(
        project_path=base,
        corpus={},
        projects=[
            FrameworkDetection(
                framework=graph.framework,
                routing_style="config",
                confidence="high",
                root="app",
            )
            for graph in graphs
        ],
    )
    monkeypatch.setattr(funnels, "run_prerequisites", lambda path: context)
    monkeypatch.setattr(
        funnels,
        "extract_journeys",
        lambda context, build_paths=True: list(graphs),
    )
    return funnels.query_funnel(base, route, **kwargs)


def _chain(base: Path) -> JourneyGraph:
    return _graph(
        base,
        [_route("/"), _route("/cart"), _route("/checkout")],
        [_edge("/", "/cart"), _edge("/cart", "/checkout")],
    )


def test_all_entries_finds_the_linear_funnel(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    payload = _run(monkeypatch, tmp_path, [_chain(tmp_path)], "/checkout")

    project = payload["projects"][0]
    assert project["root"] == "."
    assert project["entry_routes"] == ["/"]
    assert project["entries_considered"] == project["total_entries"] == 1

    answer = payload["answer"]
    assert answer["path_count"] == 1
    assert answer["paths_available"] == 1
    assert answer["confidence"] == "high"
    assert answer["truncated"] is False

    result = payload["results"][0]
    assert result["id"] == "route:.:/checkout"
    paths = result["data"]["funnels"]["/checkout"]
    assert paths[0]["steps"] == ["/", "/cart", "/checkout"]
    assert [edge["from"] for edge in paths[0]["edges"]] == ["/", "/cart"]
    assert paths[0]["entry"]["route"] == "/"
    assert paths[0]["target"]["route"] == "/checkout"


def test_entry_set_skips_inbound_routes_but_always_keeps_root(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    graph = _graph(
        tmp_path,
        [_route("/"), _route("/cart"), _route("/signin")],
        [_edge("/", "/cart"), _edge("/cart", "/")],
    )

    payload = _run(monkeypatch, tmp_path, [graph], "/cart")

    # ``/`` is always an entry even when it has inbound edges (doc §6 rule).
    assert payload["projects"][0]["entry_routes"] == ["/", "/signin"]


def test_shared_chrome_edges_are_attributed_to_the_entry(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    layout = "src/layout/AppLayout.tsx"
    graph = _graph(
        tmp_path,
        [
            _route("/", layout=layout, is_index=True),
            _route("/calendar", layout=layout),
            _route("/profile", layout=layout),
        ],
        [_edge(None, "/calendar"), _edge(None, "/profile")],
    )

    payload = _run(monkeypatch, tmp_path, [graph], "/calendar")

    # Known artifact: every shared-chrome edge is attributed to whichever entry
    # is being enumerated, so /profile also "links" to /calendar. Documented in
    # schema/README.md rather than silently de-duplicated.
    steps = sorted(
        path["steps"]
        for path in payload["results"][0]["data"]["funnels"]["/calendar"]
    )
    assert steps == [["/", "/calendar"], ["/profile", "/calendar"]]
    assert payload["projects"][0]["entry_routes"] == ["/", "/calendar", "/profile"]


def test_scope_from_uses_only_the_given_entry(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    graph = _graph(
        tmp_path,
        [_route("/"), _route("/cart"), _route("/checkout")],
        [_edge("/", "/cart"), _edge("/cart", "/checkout")],
    )

    payload = _run(
        monkeypatch, tmp_path, [graph], "/checkout", scope="from", from_route="/cart"
    )

    assert payload["filters"]["scope"] == "from"
    assert payload["filters"]["from"] == "/cart"
    assert payload["projects"][0]["entry_routes"] == ["/cart"]
    assert payload["answer"]["path_count"] == 1


def test_scope_from_rejects_unknown_route(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with pytest.raises(ValueError, match="not in any project route table"):
        _run(
            monkeypatch,
            tmp_path,
            [_chain(tmp_path)],
            "/checkout",
            scope="from",
            from_route="/missing",
        )


def test_scope_default_uses_the_single_default_start(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    payload = _run(monkeypatch, tmp_path, [_chain(tmp_path)], "/cart", scope="default")

    assert payload["projects"][0]["entry_routes"] == ["/"]
    assert payload["answer"]["path_count"] == 1


def test_top_k_caps_display_without_claiming_truncation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    graph = _graph(
        tmp_path,
        [_route("/"), _route("/a"), _route("/b"), _route("/t")],
        [_edge("/", "/a"), _edge("/", "/b"), _edge("/a", "/t"), _edge("/b", "/t")],
    )

    payload = _run(monkeypatch, tmp_path, [graph], "/t", top_k=1)

    result = payload["results"][0]
    assert len(result["data"]["funnels"]["/t"]) == 1
    assert result["data"]["paths_available"] == 2
    assert result["data"]["truncated"] is False
    assert payload["answer"]["path_count"] == 1
    assert payload["answer"]["paths_available"] == 2


def test_max_paths_total_marks_truncation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    graph = _graph(
        tmp_path,
        [_route("/"), _route("/a"), _route("/b"), _route("/c"), _route("/t")],
        [
            _edge("/", "/a"),
            _edge("/", "/b"),
            _edge("/", "/c"),
            _edge("/a", "/t"),
            _edge("/b", "/t"),
            _edge("/c", "/t"),
        ],
    )

    payload = _run(monkeypatch, tmp_path, [graph], "/t", max_paths_total=2)

    result = payload["results"][0]
    assert result["data"]["paths_available"] == 2
    assert result["data"]["truncated"] is True
    assert payload["answer"]["truncated"] is True


def test_no_inbound_edges_is_reported_as_provable_absence(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    graph = _graph(tmp_path, [_route("/"), _route("/orphan")], [])

    payload = _run(monkeypatch, tmp_path, [graph], "/orphan")

    assert payload["answer"]["path_count"] == 0
    kinds = {row["kind"] for row in payload["unresolved"]}
    assert "no_inbound_edges" in kinds


def test_unreachable_cycle_without_entry_is_not_overclaimed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    graph = _graph(
        tmp_path,
        [_route("/a"), _route("/b")],
        [_edge("/a", "/b"), _edge("/b", "/a")],
    )

    payload = _run(monkeypatch, tmp_path, [graph], "/b")

    assert payload["projects"][0]["entry_routes"] == []
    assert payload["answer"]["path_count"] == 0
    kinds = {row["kind"] for row in payload["unresolved"]}
    assert kinds == {"no_path_in_graph"}


def test_depth_bounded_absence_is_labelled_not_proven(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    graph = _graph(
        tmp_path,
        [_route("/"), _route("/a"), _route("/b"), _route("/c")],
        [_edge("/", "/a"), _edge("/a", "/b"), _edge("/b", "/c")],
    )

    payload = _run(monkeypatch, tmp_path, [graph], "/c", max_depth=2)

    row = payload["unresolved"][0]
    assert row["kind"] == "no_path_within_max_depth"
    assert row["max_depth"] == 2
    assert "unreachable" not in row["message"]


def test_per_entry_cap_marks_absence_unproven(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    graph = _graph(
        tmp_path,
        [_route("/"), _route("/a"), _route("/b"), _route("/c")],
        [_edge("/", "/a"), _edge("/", "/b"), _edge("/", "/c")],
    )

    payload = _run(monkeypatch, tmp_path, [graph], "/c", max_paths_per_entry=1)

    row = payload["unresolved"][0]
    assert row["kind"] == "enumeration_truncated"
    assert "unproven" in row["message"]


def test_entry_cap_marks_absence_unproven(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    graph = _graph(
        tmp_path,
        [_route("/a"), _route("/z"), _route("/t")],
        [_edge("/z", "/t")],
    )

    payload = _run(monkeypatch, tmp_path, [graph], "/t", max_entries=1)

    project = payload["projects"][0]
    assert project["entry_routes"] == ["/a"]
    assert project["total_entries"] == 2
    assert project["truncated"] is True
    row = payload["unresolved"][0]
    assert row["kind"] == "entries_truncated"


def test_target_not_found_returns_no_results(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    payload = _run(monkeypatch, tmp_path, [_chain(tmp_path)], "/nope")

    assert payload["answer"] is None
    assert payload["results"] == []
    assert payload["counts"] == {}
    assert payload["unresolved"][0]["kind"] == "target_not_found"


def test_parameterised_route_is_not_expanded(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    graph = _graph(tmp_path, [_route("/"), _route("/users/:id")], [_edge("/", "/users/:id")])

    payload = _run(monkeypatch, tmp_path, [graph], "/users/42")

    assert payload["unresolved"][0]["kind"] == "target_not_found"


def test_casefold_match_is_reported(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    graph = _graph(tmp_path, [_route("/"), _route("/Checkout")], [_edge("/", "/Checkout")])

    payload = _run(monkeypatch, tmp_path, [graph], "/checkout")

    assert payload["results"][0]["title"] == "/Checkout"


def test_ambiguous_casefold_target_returns_candidates_not_a_guess(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    graph = _graph(
        tmp_path,
        [_route("/"), _route("/LOGIN"), _route("/Login")],
        [_edge("/", "/LOGIN")],
    )

    payload = _run(monkeypatch, tmp_path, [graph], "/login")

    assert payload["results"] == []
    row = payload["unresolved"][0]
    assert row["kind"] == "ambiguous_target"
    assert row["candidates"] == ["/LOGIN", "/Login"]


def test_multi_project_aggregates_and_keeps_ids_unique(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    web = _chain(tmp_path)
    mobile = JourneyGraph(
        framework="expo-router",
        project_root=tmp_path / "app" / "mobile",
        routes=(_route("/"), _route("/cart"), _route("/checkout")),
        edges=(_edge("/", "/cart"), _edge("/cart", "/checkout")),
    )

    payload = _run(monkeypatch, tmp_path, [web, mobile], "/checkout")

    assert payload["answer"]["project_roots"] == [".", "mobile"]
    assert payload["answer"]["path_count"] == 2
    assert {result["id"] for result in payload["results"]} == {
        "route:.:/checkout",
        "route:mobile:/checkout",
    }


def test_answer_confidence_is_the_weakest_project(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    web = _chain(tmp_path)
    weak = JourneyGraph(
        framework="expo-router",
        project_root=tmp_path / "app" / "mobile",
        routes=(_route("/"), _route("/cart"), _route("/checkout")),
        edges=(
            _edge("/", "/cart", confidence=Confidence.MEDIUM),
            _edge("/cart", "/checkout"),
        ),
    )

    payload = _run(monkeypatch, tmp_path, [web, weak], "/checkout")

    assert payload["answer"]["confidence"] == "medium"


def test_gaps_are_carried_with_project_root(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from rhumb.journeys.types import JourneyGap

    graph = JourneyGraph(
        framework="react-router",
        project_root=tmp_path / "app",
        routes=(_route("/"),),
        edges=(),
        gaps=(
            JourneyGap(
                message="nav target not in route tree: /legacy",
                source_file="src/Sidebar.tsx",
                source_line=4,
                confidence=Confidence.MEDIUM,
            ),
        ),
    )

    payload = _run(monkeypatch, tmp_path, [graph], "/")

    assert payload["gaps"] == [
        {
            "project_root": ".",
            "message": "nav target not in route tree: /legacy",
            "confidence": "medium",
            "source_file": "src/Sidebar.tsx",
            "source_line": 4,
        }
    ]


def test_missing_edge_evidence_is_labelled() -> None:
    """Defensive branch: a path hop with no candidate edge must not look exact."""
    entry = _route("/")
    target = _route("/t")
    path, evidence, missing = funnels._path_object(
        steps=("/", "/t"),
        adjacency={},
        entry_route=entry,
        target_route=target,
    )

    assert missing is True
    assert path["confidence"] == "low"
    assert path["edges"][0]["evidence"] == []
    assert evidence == []


# --------------------------------------------------------------------------
# End to end on the real framework fixtures
# --------------------------------------------------------------------------


@pytest.mark.parametrize("name", sorted(FIXTURES))
def test_funnel_works_on_every_supported_framework(name: str, tmp_path: Path) -> None:
    from tests.app_fixtures import FIXTURES as BUILDERS

    app = BUILDERS[name](tmp_path)
    payload = funnels.query_codebase(app, "what leads to /checkout?")

    assert payload["answer"] is not None
    assert payload["answer"]["path_count"] >= 1
    result = payload["results"][0]
    paths = result["data"]["funnels"]["/checkout"]
    assert paths[0]["steps"][-1] == "/checkout"
    for edge in paths[0]["edges"]:
        assert edge["evidence"], "every hop needs file:line evidence"
    assert payload["projects"][0]["framework"] in {
        "react-router",
        "tanstack-router",
        "expo-router",
    }


@pytest.mark.parametrize("name", sorted(FIXTURES))
def test_every_enumerated_path_ends_at_the_target(name: str, tmp_path: Path) -> None:
    from tests.app_fixtures import FIXTURES as BUILDERS

    app = BUILDERS[name](tmp_path)
    payload = funnels.query_codebase(app, "what leads to /cart?")

    for path in payload["results"][0]["data"]["funnels"]["/cart"]:
        assert path["steps"][-1] == "/cart"


def test_dollar_param_target_is_extracted_intact() -> None:
    """TanStack param routes use ``$name`` segments; the tokenizer must keep them."""
    from rhumb.query.intent import classify

    resolution = classify("what leads to /project/$projectId/home?")
    assert resolution.target == "/project/$projectId/home"

    plain = classify("what leads to /onboarding-chat")
    assert plain.target == "/onboarding-chat"


def test_shared_chrome_hop_is_labelled(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    graph = _graph(
        tmp_path,
        [_route("/"), _route("/profile"), _route("/calendar")],
        [_edge("/", "/profile"), _edge(None, "/calendar")],
    )

    payload = _run(
        monkeypatch, tmp_path, [graph], "/calendar", scope="from", from_route="/profile"
    )

    edges = payload["results"][0]["data"]["funnels"]["/calendar"][0]["edges"]
    assert edges[0]["shared_chrome"] is True
    assert edges[0]["evidence"][0]["kind"] == "link"
