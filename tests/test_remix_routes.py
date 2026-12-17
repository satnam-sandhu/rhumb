"""Remix filesystem route conventions + Link/navigate/redirect tests."""

from __future__ import annotations

from pathlib import Path

from rhumb.framework import FrameworkDetection
from rhumb.journeys.parse_js import parse_js_ts
from rhumb.journeys.paths import build_journeys
from rhumb.journeys.remix import (
    RemixExtractor,
    collect_layouts,
    extract_filesystem_routes,
    extract_nav_from_parse,
    extract_navigation,
    extract_routes,
    file_to_route_url,
    find_routes_dir,
    match_route_pattern,
    normalize_url_path,
    soften_template_to,
)


def _touch(path: Path, body: str = "export default function Route() { return <Outlet /> }\n") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")


def _fixture(tmp: Path) -> Path:
    _touch(
        tmp / "package.json",
        '{"name":"remix-sample","dependencies":{"@remix-run/react":"2.15.0","@remix-run/node":"2.15.0"}}\n',
    )
    _touch(tmp / "app" / "root.tsx", "export default function App() { return <Outlet />; }\n")
    routes = tmp / "app" / "routes"
    _touch(
        routes / "_index.tsx",
        'import { Link, NavLink, useNavigate } from "@remix-run/react";\n'
        "export default function Index() {\n"
        "  const navigate = useNavigate();\n"
        "  const slug = 'hello';\n"
        "  return (\n"
        "    <div>\n"
        '      <Link to="/about">About</Link>\n'
        '      <Link to="/blog">Blog</Link>\n'
        '      <NavLink to="/login">Login</NavLink>\n'
        '      <Link to={`/blog/${slug}`}>Post</Link>\n'
        '      <Link to="/users/123">User</Link>\n'
        '      <Link to="/missing">Missing</Link>\n'
        '      <a href="/terms">Terms</a>\n'
        '      <button onClick={() => navigate("/blog")}>Go</button>\n'
        "    </div>\n"
        "  );\n"
        "}\n",
    )
    _touch(
        routes / "about.tsx",
        'import { redirect } from "@remix-run/node";\n'
        "export function loader() {\n"
        '  return redirect("/login");\n'
        "}\n"
        "export default function About() { return <div />; }\n",
    )
    _touch(routes / "terms.tsx")
    _touch(routes / "blog.tsx")
    _touch(routes / "blog._index.tsx")
    _touch(routes / "blog.$slug.tsx")
    _touch(routes / "users.$id.tsx")
    _touch(routes / "_auth.tsx")
    _touch(routes / "_auth.login.tsx")
    _touch(routes / "concerts_.$city.tsx")
    _touch(routes / "$.tsx")
    _touch(routes / "about.test.tsx")  # ignored
    return tmp


def test_file_to_route_url_conventions(tmp_path: Path) -> None:
    assert file_to_route_url(Path("_index.tsx")) == ("/", True, False)
    assert file_to_route_url(Path("about.tsx")) == ("/about", False, False)
    assert file_to_route_url(Path("blog._index.tsx")) == ("/blog", True, False)
    assert file_to_route_url(Path("blog.$slug.tsx")) == ("/blog/$slug", False, False)
    assert file_to_route_url(Path("users.$id.tsx")) == ("/users/$id", False, False)
    assert file_to_route_url(Path("_auth.login.tsx")) == ("/login", False, False)
    assert file_to_route_url(Path("concerts_.$city.tsx")) == (
        "/concerts/$city",
        False,
        False,
    )
    assert file_to_route_url(Path("$.tsx")) == ("*", False, True)
    assert file_to_route_url(Path("_auth.tsx")) is None

    assert find_routes_dir(tmp_path) is None
    routes = tmp_path / "app" / "routes"
    routes.mkdir(parents=True)
    assert find_routes_dir(tmp_path) == routes.resolve()


def test_extract_filesystem_routes_layouts_and_dynamics(tmp_path: Path) -> None:
    _fixture(tmp_path)
    routes, gaps, meta = extract_routes(tmp_path)
    by_path = {r.url_path: r for r in routes}

    assert set(by_path) == {
        "/",
        "/about",
        "/terms",
        "/login",
        "/blog",
        "/blog/$slug",
        "/users/$id",
        "/concerts/$city",
        "*",
    }
    assert meta["route_source"] == "filesystem"
    assert meta["dynamic_form"] == "remix"
    assert meta["routes_dir"] == "app/routes"
    assert by_path["/"].is_index
    assert by_path["/blog"].is_index
    assert by_path["/blog"].layout == "app/routes/blog.tsx"
    assert by_path["/blog/$slug"].layout == "app/routes/blog.tsx"
    assert by_path["/login"].layout == "app/routes/_auth.tsx"
    assert by_path["/about"].layout == "app/root.tsx"
    assert by_path["/users/$id"].confidence.value == "medium"
    assert by_path["*"].is_wildcard
    assert not any("test" in (r.component or "") for r in routes)
    assert not gaps

    root = find_routes_dir(tmp_path)
    assert root is not None
    layouts = collect_layouts(root, root / "blog.$slug.tsx", tmp_path)
    assert layouts == ["app/routes/blog.tsx"]


def test_dynamic_matching_and_templates() -> None:
    known = {"/blog/$slug", "/blogs/$id", "/about", "*"}
    assert normalize_url_path("/about/?x=1#y") == "/about"
    assert match_route_pattern("/blog/hello", known) == "/blog/$slug"
    assert match_route_pattern("/users/123", known) == "*"
    assert soften_template_to("/blog/${slug}", known) == "/blog/$slug"
    assert soften_template_to("/missing/${x}", {"/blog/$slug"}) is None


def test_link_navigate_redirect_navigation(tmp_path: Path) -> None:
    _fixture(tmp_path)
    graph = RemixExtractor().extract(
        tmp_path,
        FrameworkDetection(
            framework="remix",
            routing_style="file-based",
            confidence="high",
            signals=["dependency: remix"],
        ),
    )
    targets = {(edge.from_path, edge.to_path, edge.kind) for edge in graph.edges}

    assert ("/", "/about", "link") in targets
    assert ("/", "/blog", "link") in targets
    assert ("/", "/login", "link") in targets
    assert ("/", "/blog/$slug", "link") in targets
    assert ("/", "/users/$id", "link") in targets
    assert ("/", "/terms", "anchor") in targets
    assert ("/", "/blog", "navigate") in targets
    assert ("/about", "/login", "redirect") in targets
    assert ("/", "*", "link") in targets  # /missing matches splat route
    assert not any(edge.to_path.startswith("http") for edge in graph.edges)

    journeys = build_journeys(graph)
    assert graph.meta["dynamic_form"] == "remix"
    assert any(path.steps[0] == "/" for path in journeys)


def test_dynamic_link_and_navigate_gaps(tmp_path: Path) -> None:
    _touch(tmp_path / "package.json", '{"dependencies":{"@remix-run/react":"2.15.0"}}\n')
    routes = tmp_path / "app" / "routes"
    _touch(tmp_path / "app" / "root.tsx")
    _touch(routes / "_index.tsx")
    _touch(routes / "about.tsx")
    src = routes / "_index.tsx"
    src.write_text(
        'import { Link, useNavigate } from "@remix-run/react";\n'
        "export default function Index({ target }: { target: string }) {\n"
        "  const nav = useNavigate();\n"
        "  return (\n"
        "    <div>\n"
        '      <Link to={target}>Dynamic</Link>\n'
        "      <button onClick={() => nav(target)}>Go</button>\n"
        "    </div>\n"
        "  );\n"
        "}\n",
        encoding="utf-8",
    )
    parsed = parse_js_ts(src)
    edges, gaps = extract_nav_from_parse(
        parsed, "app/routes/_index.tsx", "/", project_dir=tmp_path
    )
    assert edges == []
    assert any("dynamic Link to unresolved" in g.message for g in gaps)
    assert any("dynamic nav target unresolved" in g.message for g in gaps)


def test_redirect_object_and_missing_route_gap(tmp_path: Path) -> None:
    _fixture(tmp_path)
    # Remove splat so /missing is genuinely absent.
    (tmp_path / "app" / "routes" / "$.tsx").unlink()
    _touch(
        tmp_path / "app" / "routes" / "about.tsx",
        'import { Link } from "@remix-run/react";\n'
        "export default function About() {\n"
        '  return <Link to="/missing">Missing</Link>;\n'
        "}\n",
    )
    edges, gaps = extract_navigation(tmp_path, extract_routes(tmp_path)[0])
    assert any(e.to_path == "/missing" for e in edges)
    assert any("nav target not in route tree: /missing" in g.message for g in gaps)
