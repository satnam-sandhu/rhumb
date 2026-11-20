"""Regressions found by running Rhumb on two real TanStack Router apps.

Each test is a minimal reproduction; the real repos are not fixtures.
"""

from __future__ import annotations

from pathlib import Path

from rhumb.analysis import run_prerequisites
from rhumb.events import extract_events
from rhumb.journey import extract_journeys


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _app(tmp: Path) -> Path:
    app = tmp / "app"
    _write(
        app,
        "package.json",
        '{"name":"real","dependencies":{"@tanstack/react-router":"1.132.0",'
        '"react":"19.1.1"}}\n',
    )
    _write(
        app,
        "src/routes/__root.tsx",
        "export const Route = createRootRoute({ component: Outlet });\n",
    )
    _write(
        app,
        "src/routes/_shell.tsx",
        "export const Route = createFileRoute('/_shell')({ component: Shell });\n",
    )
    _write(
        app,
        "src/routes/_shell.agents.tsx",
        "export const Route = createFileRoute('/_shell/agents')({ component: Agents });\n",
    )
    _write(
        app,
        "src/routes/_shell.build.index.tsx",
        "export const Route = createFileRoute('/_shell/build/')({ component: Build });\n",
    )
    _write(
        app,
        "src/routes/blog.tsx",
        "export const Route = createFileRoute('/blog')({ component: Blog });\n",
    )
    _write(
        app,
        "src/routes/blog.index.tsx",
        "export const Route = createFileRoute('/blog/')({ component: BlogIndex });\n",
    )
    _write(
        app,
        "src/routes/blog.$slug.tsx",
        "export const Route = createFileRoute('/blog/$slug')({ component: Post });\n",
    )
    _write(
        app,
        "src/components/nav.tsx",
        'import { useNavigate } from "@tanstack/react-router";\n'
        "export function Nav() {\n"
        "  const navigate = useNavigate();\n"
        "  const open = () => navigate({ to: '.', search: (prev) => prev });\n"
        "  return <button onClick={open}>open</button>;\n"
        "}\n",
    )
    return app


def test_flat_file_routes_report_their_real_parent_layout(tmp_path: Path) -> None:
    app = _app(tmp_path)
    graph = extract_journeys(run_prerequisites(app))[0]
    layouts = {route.url_path: route.layout for route in graph.routes}

    assert layouts["/agents"] == "src/routes/_shell.tsx"
    assert layouts["/build"] == "src/routes/_shell.tsx"
    assert layouts["/blog"] == "src/routes/blog.tsx"
    assert layouts["/blog/$slug"] == "src/routes/blog.tsx"


def test_self_relative_navigation_is_not_a_missing_route(tmp_path: Path) -> None:
    app = _app(tmp_path)
    graph = extract_journeys(run_prerequisites(app))[0]

    messages = [gap.message for gap in graph.gaps]
    assert "nav target not in route tree: /." not in messages
    assert not [edge for edge in graph.edges if edge.to_path == "/."]


def test_non_utf8_prose_file_does_not_break_nav_or_event_scan(tmp_path: Path) -> None:
    app = _app(tmp_path)
    bad = app / "src" / "components" / "brand.tsx"
    bad.parent.mkdir(parents=True, exist_ok=True)
    bad.write_bytes(b"export const note = 'None captured yet \x97';\n")

    # Nav scanning must not crash on the undecodable source.
    graph = extract_journeys(run_prerequisites(app))[0]
    assert graph.routes

    # The file contains no detector import, so it is not an event-coverage gap.
    scan = extract_events(run_prerequisites(app))
    assert scan.complete is True
    assert all(index.coverage.parse_failures == 0 for index in scan.indexes)
