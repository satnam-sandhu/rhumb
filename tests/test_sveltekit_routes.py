"""SvelteKit filesystem routes + Svelte markup/script navigation tests."""

from __future__ import annotations

from pathlib import Path

from rhumb.framework import FrameworkDetection
from rhumb.journeys.parse_js import parse_js_ts
from rhumb.journeys.paths import build_journeys
from rhumb.journeys.sveltekit import (
    SvelteKitExtractor,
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


def _touch(path: Path, body: str = "<div />\n") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")


def _fixture(tmp: Path) -> Path:
    _touch(
        tmp / "package.json",
        '{"name":"sk-sample","dependencies":{"@sveltejs/kit":"2.0.0","svelte":"5.0.0"}}\n',
    )
    _touch(tmp / "src" / "routes" / "+layout.svelte", "<slot />\n")
    _touch(
        tmp / "src" / "routes" / "+page.svelte",
        """<script lang="ts">
  import { goto } from '$app/navigation';
  import { redirect } from '@sveltejs/kit';
  const id = '42';
  function go() {
    goto('/about');
    goto(`/users/${id}`);
    redirect(303, '/login');
  }
</script>
<div>
  <a href="/blog">Blog</a>
  <a href={`/users/${id}`}>User</a>
  <a href="/users/123">Concrete user</a>
  <a href="https://example.com">External</a>
  <a href="/missing">Missing</a>
  <Button href="/pricing/" />
</div>
""",
    )
    _touch(tmp / "src" / "routes" / "about" / "+page.svelte")
    _touch(tmp / "src" / "routes" / "(marketing)" / "pricing" / "+page.svelte")
    _touch(tmp / "src" / "routes" / "blog" / "+layout.svelte")
    _touch(tmp / "src" / "routes" / "blog" / "+page.svelte")
    _touch(tmp / "src" / "routes" / "users" / "[id]" / "+page.svelte")
    _touch(tmp / "src" / "routes" / "docs" / "[...slug]" / "+page.svelte")
    _touch(tmp / "src" / "routes" / "login" / "+page.svelte")
    _touch(
        tmp / "src" / "routes" / "login" / "+page.server.ts",
        "import { redirect } from '@sveltejs/kit';\n"
        "export function load() {\n  throw redirect(303, '/about');\n}\n",
    )
    _touch(tmp / "src" / "routes" / "api" / "+server.ts", "export function GET() {}\n")
    _touch(tmp / "src" / "routes" / "+error.svelte")
    _touch(tmp / "src" / "routes" / "components" / "Button.svelte")
    return tmp


def test_file_to_route_url_and_roots(tmp_path: Path) -> None:
    assert file_to_route_url(Path("+page.svelte")) == ("/", True, False)
    assert file_to_route_url(Path("about/+page.svelte")) == ("/about", False, False)
    assert file_to_route_url(Path("(marketing)/pricing/+page.svelte")) == (
        "/pricing",
        False,
        False,
    )
    assert file_to_route_url(Path("users/[id]/+page.svelte")) == (
        "/users/[id]",
        False,
        False,
    )
    assert file_to_route_url(Path("docs/[...slug]/+page.svelte")) == (
        "/docs/[...slug]",
        False,
        True,
    )
    assert file_to_route_url(Path("guides/[[...slug]]/+page.svelte")) == (
        "/guides/[[...slug]]",
        False,
        True,
    )
    assert file_to_route_url(Path("+layout.svelte")) is None
    assert file_to_route_url(Path("api/+server.ts")) is None
    assert file_to_route_url(Path("components/Button.svelte")) is None

    assert find_routes_dir(tmp_path) is None
    routes = tmp_path / "src" / "routes"
    routes.mkdir(parents=True)
    assert find_routes_dir(tmp_path) == routes.resolve()


def test_svelte_config_routes_override(tmp_path: Path) -> None:
    custom = tmp_path / "src" / "pages"
    custom.mkdir(parents=True)
    _touch(tmp_path / "svelte.config.js", "export default { kit: { files: { routes: 'src/pages' } } };\n")
    assert find_routes_dir(tmp_path) == custom.resolve()


def test_extract_filesystem_routes_layouts_and_groups(tmp_path: Path) -> None:
    _fixture(tmp_path)
    routes, gaps, meta = extract_routes(tmp_path)
    by_path = {r.url_path: r for r in routes}

    assert set(by_path) == {
        "/",
        "/about",
        "/pricing",
        "/blog",
        "/users/[id]",
        "/docs/[...slug]",
        "/login",
    }
    assert meta["route_source"] == "filesystem"
    assert meta["dynamic_form"] == "sveltekit"
    assert meta["routes_dir"] == "src/routes"
    assert "/" in by_path and by_path["/"].is_index
    assert by_path["/blog"].layout == "src/routes/blog/+layout.svelte"
    assert by_path["/about"].layout == "src/routes/+layout.svelte"
    assert by_path["/users/[id]"].confidence.value == "medium"
    assert by_path["/docs/[...slug]"].is_wildcard
    assert not any("Button" in (r.component or "") for r in routes)
    assert not gaps

    root = find_routes_dir(tmp_path)
    assert root is not None
    layouts = collect_layouts(root, root / "blog" / "+page.svelte", tmp_path)
    assert [Path(x).name for x in layouts] == ["+layout.svelte", "+layout.svelte"]


def test_dynamic_matching_and_templates() -> None:
    known = {"/users/[id]", "/docs/[...slug]", "/guides/[[...slug]]", "/about"}
    assert normalize_url_path("/about/?x=1#y") == "/about"
    assert match_route_pattern("/users/123", known) == "/users/[id]"
    assert match_route_pattern("/docs/a/b", known) == "/docs/[...slug]"
    assert match_route_pattern("/guides", known) == "/guides/[[...slug]]"
    assert match_route_pattern("/missing/a/b/c", known) is None
    assert soften_template_to("/users/${id}", known) == "/users/[id]"
    assert soften_template_to("/docs/${a}/${b}", known) == "/docs/[...slug]"
    assert soften_template_to("/missing/${id}", known) is None


def test_svelte_markup_and_script_navigation(tmp_path: Path) -> None:
    _fixture(tmp_path)
    graph = SvelteKitExtractor().extract(
        tmp_path,
        FrameworkDetection(
            framework="sveltekit",
            routing_style="file-based",
            confidence="high",
            signals=["dependency: @sveltejs/kit"],
        ),
    )
    targets = {(edge.from_path, edge.to_path, edge.kind) for edge in graph.edges}

    assert ("/", "/blog", "anchor") in targets
    assert ("/", "/users/[id]", "anchor") in targets
    assert ("/", "/pricing", "link") in targets
    assert ("/", "/about", "navigate") in targets
    assert ("/", "/users/[id]", "navigate") in targets
    assert ("/", "/login", "redirect") in targets
    assert ("/login", "/about", "redirect") in targets
    assert not any(edge.to_path.startswith("http") for edge in graph.edges)
    assert any("nav target not in route tree: /missing" in g.message for g in graph.gaps)
    assert not any("login" in g.message and "parse failed" in g.message for g in graph.gaps)

    journeys = build_journeys(graph)
    assert graph.meta["dynamic_form"] == "sveltekit"
    assert any(path.steps[0] == "/" for path in journeys)


def test_script_parse_goto_and_redirect_aliases(tmp_path: Path) -> None:
    src = tmp_path / "nav.ts"
    src.write_text(
        "import { goto as nav } from '$app/navigation';\n"
        "import { redirect as bounce } from '@sveltejs/kit';\n"
        "export function go(id: string) {\n"
        "  nav(`/users/${id}`);\n"
        "  bounce('/login');\n"
        "}\n",
        encoding="utf-8",
    )
    parsed = parse_js_ts(src)
    edges, gaps = extract_nav_from_parse(parsed, "nav.ts", "/")
    targets = {(edge.to_path, edge.kind) for edge in edges}
    assert ("/users/${id}", "navigate") in targets
    assert ("/login", "redirect") in targets
    assert not gaps


def test_missing_routes_dir_gap(tmp_path: Path) -> None:
    _touch(tmp_path / "package.json", '{"dependencies":{"@sveltejs/kit":"2.0.0"}}\n')
    routes, gaps = extract_filesystem_routes(tmp_path)
    assert routes == []
    assert any("no SvelteKit src/routes" in g.message for g in gaps)
