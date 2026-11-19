"""Event → route linking: page file, layout, stem, and the cases that must not link."""

from __future__ import annotations

from pathlib import Path

from rhumb.analysis import run_prerequisites
from rhumb.events import EventIndex, EventRecord, extract_events, link_events
from rhumb.journey import extract_journeys
from rhumb.journeys.types import Confidence, JourneyGraph, RouteNode, RouteSource
from tests.app_fixtures import write_events_app, write_events_monorepo, write_expo_app, write_tanstack_app


def _links_for(app: Path) -> dict[str, list[tuple[str, str]]]:
    context = run_prerequisites(app)
    scan = extract_events(context)
    links: dict[str, list[tuple[str, str]]] = {}
    for index in scan.indexes:
        for graph in extract_journeys(context, build_paths=False):
            if graph.project_root.resolve() != index.project_root.resolve():
                continue
            for (_, name), routes in link_events(index, graph).items():
                links[name] = [(route.route, route.method) for route in routes]
    return links


def test_page_file_layout_and_unlinked(tmp_path: Path) -> None:
    links = _links_for(write_events_app(tmp_path))

    assert links["payment_completed"] == [("/checkout", "page_file")]
    assert links["purchase_completed"] == [("/checkout", "page_file")]
    assert links["signin_viewed"] == [("/signin", "page_file")]
    assert links["cart_cta_clicked"] == [("/", "page_file")]
    assert links["layout_viewed"] == [
        ("/", "layout"),
        ("/cart", "layout"),
        ("/checkout", "layout"),
        ("/orders", "layout"),
    ]
    assert "app_started" not in links  # shared wrapper file: no route claims it


def test_tanstack_and_expo_use_the_route_file(tmp_path: Path) -> None:
    tanstack = write_tanstack_app(tmp_path / "tanstack")
    (tanstack / "src" / "routes" / "cart.tsx").write_text(
        'import posthog from "posthog-js";\n'
        'import { createFileRoute } from "@tanstack/react-router";\n'
        "export const Route = createFileRoute('/cart')({ component: Cart });\n"
        'export function Cart() { posthog.capture("cart_viewed"); return <div />; }\n',
        encoding="utf-8",
    )
    assert _links_for(tanstack)["cart_viewed"] == [("/cart", "page_file")]

    expo = write_expo_app(tmp_path / "expo")
    (expo / "app" / "checkout.tsx").write_text(
        'import posthog from "posthog-js";\n'
        'export default function Checkout() { posthog.capture("checkout_viewed"); return null; }\n',
        encoding="utf-8",
    )
    assert _links_for(expo)["checkout_viewed"] == [("/checkout", "page_file")]


def _graph(base: Path, routes: list[RouteNode]) -> JourneyGraph:
    return JourneyGraph(
        framework="react-router",
        project_root=base / "app",
        routes=tuple(routes),
    )


def _route(path: str, *, component: str | None, source_file: str = "src/App.tsx",
           layout: str | None = None, source: RouteSource = RouteSource.CONFIG_AST) -> RouteNode:
    return RouteNode(
        url_path=path,
        component=component,
        source_file=source_file,
        source_line=1,
        layout=layout,
        confidence=Confidence.HIGH,
        source=source,
    )


def _index(base: Path, name: str, source_file: str) -> EventIndex:
    root = base / "app"
    record = EventRecord(
        name=name,
        callee="posthog.capture",
        detector="posthog",
        source_file=source_file,
        source_line=3,
        project_root=root,
    )
    return EventIndex(project_root=root, records=(record,))


def test_a_shared_component_links_to_every_route(tmp_path: Path) -> None:
    base = tmp_path
    (base / "app").mkdir()
    graph = _graph(
        base,
        [
            _route("/a", component="src/pages/Shared.tsx"),
            _route("/b", component="src/pages/Shared.tsx"),
        ],
    )
    links = link_events(_index(base, "shared_event", "src/pages/Shared.tsx"), graph)

    assert [(link.route, link.method) for link in links[(graph.project_root, "shared_event")]] == [
        ("/a", "page_file"),
        ("/b", "page_file"),
    ]


def test_a_route_config_file_is_never_a_page_file(tmp_path: Path) -> None:
    base = tmp_path
    (base / "app").mkdir()
    graph = _graph(
        base,
        [
            _route(
                "/virtual",
                component=None,
                source_file="src/routes.ts",
                source=RouteSource.CONFIG_AST,
            ),
            _route(
                "/generated",
                component=None,
                source_file="src/routeTree.gen.ts",
                source=RouteSource.GENERATED,
            ),
        ],
    )
    index = _index(base, "config_event", "src/routes.ts")
    index = EventIndex(
        project_root=index.project_root,
        records=index.records
        + (
            EventRecord(
                name="generated_event",
                callee="posthog.capture",
                detector="posthog",
                source_file="src/routeTree.gen.ts",
                source_line=2,
                project_root=index.project_root,
            ),
        ),
    )

    assert link_events(index, graph) == {}


def test_component_stem_links_when_no_file_matches(tmp_path: Path) -> None:
    base = tmp_path
    (base / "app" / "src" / "pages").mkdir(parents=True)
    graph = _graph(base, [_route("/checkout", component="Checkout")])
    index = _index(base, "stem_event", "src/pages/Checkout.tsx")

    links = link_events(index, graph)
    routes = links[(graph.project_root, "stem_event")]
    assert [(link.route, link.method, link.confidence.value) for link in routes] == [
        ("/checkout", "component_stem", "medium")
    ]


def test_monorepo_assignment_and_unassigned_files(tmp_path: Path) -> None:
    app = write_events_monorepo(tmp_path)
    context = run_prerequisites(app)
    scan = extract_events(context)

    assert [index.project_root.as_posix().split("/")[-1] for index in scan.indexes] == ["web", "ui"]
    assert len(scan.unassigned_files) == 1
    assert scan.unassigned_files[0].endswith("scripts/track.ts")
    assert not scan.complete

    names = {index.project_root.name: index.names() for index in scan.indexes}
    assert names == {"web": ("web_started",), "ui": ("ui_clicked",)}

    # A project's events only link to that project's routes.
    for index in scan.indexes:
        for graph in extract_journeys(context, build_paths=False):
            if graph.project_root.resolve() != index.project_root.resolve():
                continue
            links = link_events(index, graph)
            for (_, name), routes in links.items():
                assert all(link.route in {"/", "/ui"} for link in routes), name