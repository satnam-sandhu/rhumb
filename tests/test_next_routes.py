"""Next.js App/Pages Router route + navigation extraction tests."""

from __future__ import annotations

from pathlib import Path

from rhumb.framework import FrameworkDetection
from rhumb.journeys.next import (
    NextExtractor,
    app_file_to_route_url,
    collect_app_layouts,
    extract_app_routes,
    extract_nav_from_parse,
    extract_navigation,
    extract_pages_routes,
    extract_routes,
    find_next_roots,
    load_path_aliases,
    match_next_route,
    normalize_url_path,
    pages_file_to_route_url,
    resolve_next_module,
    soften_template_to,
)
from rhumb.journeys.parse_js import parse_js_ts
from rhumb.journeys.paths import build_journeys


def _touch(path: Path, body: str = "export default function Page() { return null }\n") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")


def _package(root: Path, deps: str = '"next":"16.0.0","react":"19.0.0"') -> None:
    _touch(root / "package.json", f'{{"name":"next-sample","dependencies":{{{deps}}}}}\n')


def _app_tree(tmp: Path) -> Path:
    app = tmp / "app"
    _package(tmp)
    _touch(app / "layout.tsx")
    _touch(
        app / "page.tsx",
        'import Link from "next/link";\n'
        "export default function Home() {\n"
        '  return <Link href="/cart">Cart</Link>;\n'
        "}\n",
    )
    _touch(app / "(marketing)" / "about" / "page.tsx")
    _touch(app / "cart" / "page.tsx")
    _touch(app / "tools" / "page.tsx")
    _touch(app / "tools" / "[id]" / "page.tsx")
    _touch(app / "docs" / "[...slug]" / "page.tsx")
    _touch(app / "guides" / "[[...slug]]" / "page.tsx")
    _touch(app / "_components" / "Button.tsx")
    _touch(app / "not-found.tsx")
    _touch(app / "api" / "route.ts")
    _touch(app / "cart" / "layout.tsx")
    return tmp


def test_app_router_route_notation() -> None:
    assert app_file_to_route_url(Path("page.tsx")) == ("/", True, False)
    assert app_file_to_route_url(Path("about/page.tsx")) == ("/about", False, False)
    assert app_file_to_route_url(Path("(marketing)/about/page.tsx")) == (
        "/about",
        False,
        False,
    )
    assert app_file_to_route_url(Path("(app)/(tabs)/home/page.tsx")) == (
        "/home",
        False,
        False,
    )
    assert app_file_to_route_url(Path("tools/[id]/page.tsx")) == (
        "/tools/[id]",
        False,
        False,
    )
    assert app_file_to_route_url(Path("docs/[...slug]/page.tsx")) == (
        "/docs/[...slug]",
        False,
        True,
    )
    assert app_file_to_route_url(Path("guides/[[...slug]]/page.tsx")) == (
        "/guides/[[...slug]]",
        False,
        True,
    )
    assert app_file_to_route_url(Path("_components/Button/page.tsx")) is None
    assert app_file_to_route_url(Path("@modal/login/page.tsx")) is None
    assert app_file_to_route_url(Path("layout.tsx")) is None
    assert app_file_to_route_url(Path("not-found.tsx")) is None
    assert app_file_to_route_url(Path("api/route.ts")) is None


def test_pages_router_route_notation() -> None:
    assert pages_file_to_route_url(Path("index.tsx")) == ("/", True, False)
    assert pages_file_to_route_url(Path("about.tsx")) == ("/about", False, False)
    assert pages_file_to_route_url(Path("blog/index.tsx")) == ("/blog", True, False)
    assert pages_file_to_route_url(Path("blog/[slug].tsx")) == (
        "/blog/[slug]",
        False,
        False,
    )
    assert pages_file_to_route_url(Path("files/[...path].tsx")) == (
        "/files/[...path]",
        False,
        True,
    )
    assert pages_file_to_route_url(Path("api/hello.ts")) is None
    assert pages_file_to_route_url(Path("_app.tsx")) is None
    assert pages_file_to_route_url(Path("_document.tsx")) is None
    assert pages_file_to_route_url(Path("_error.tsx")) is None
    assert pages_file_to_route_url(Path("404.tsx")) is None


def test_find_roots_prefers_root_then_src(tmp_path: Path) -> None:
    assert find_next_roots(tmp_path) == {"app": None, "pages": None}
    src_app = tmp_path / "src" / "app"
    src_app.mkdir(parents=True)
    assert find_next_roots(tmp_path)["app"] == src_app.resolve()
    app = tmp_path / "app"
    app.mkdir()
    assert find_next_roots(tmp_path)["app"] == app.resolve()


def test_extract_app_routes_groups_layouts_and_gaps(tmp_path: Path) -> None:
    _app_tree(tmp_path)
    routes, gaps, meta = extract_routes(tmp_path)
    by_path = {r.url_path: r for r in routes}

    assert set(by_path) == {
        "/",
        "/about",
        "/cart",
        "/tools",
        "/tools/[id]",
        "/docs/[...slug]",
        "/guides/[[...slug]]",
    }
    assert meta["app_dir"] == "app"
    assert meta["dynamic_form"] == "next"
    assert meta["route_source"] == "filesystem"
    assert "/" in by_path and by_path["/"].is_index
    assert by_path["/cart"].source.value == "filesystem"
    assert by_path["/cart"].layout.endswith("app/cart/layout.tsx")
    assert by_path["/about"].layout.endswith("app/layout.tsx")
    assert by_path["/tools/[id]"].confidence.value == "medium"
    assert by_path["/docs/[...slug]"].is_wildcard
    assert by_path["/guides/[[...slug]]"].is_wildcard
    assert not any("Button" in (r.component or "") for r in routes)
    assert not any("api" in r.url_path for r in routes)
    assert not gaps

    app = find_next_roots(tmp_path)["app"]
    assert app is not None
    layouts = collect_app_layouts(app, app / "cart" / "page.tsx", tmp_path)
    assert [Path(item).name for item in layouts] == ["layout.tsx", "layout.tsx"]
    assert layouts[0].endswith("cart/layout.tsx")


def test_extract_src_app_and_pages_router(tmp_path: Path) -> None:
    app = tmp_path / "src" / "app"
    _package(tmp_path)
    _touch(app / "layout.tsx")
    _touch(app / "page.tsx")

    pages = tmp_path / "src" / "pages"
    _touch(pages / "_app.tsx")
    _touch(pages / "index.tsx")
    _touch(pages / "about.tsx")
    _touch(pages / "blog" / "[slug].tsx")
    _touch(pages / "api" / "hello.ts")

    routes, gaps, meta = extract_routes(tmp_path)
    by_path = {r.url_path: r for r in routes}
    assert meta["app_dir"] == "src/app"
    assert meta["pages_dir"] == "src/pages"
    assert set(by_path) == {"/", "/about", "/blog/[slug]"}
    assert by_path["/about"].layout == "src/pages/_app.tsx"
    assert any("duplicate URL /" in gap.message for gap in gaps)


def test_pages_router_only(tmp_path: Path) -> None:
    _package(tmp_path)
    pages = tmp_path / "pages"
    _touch(pages / "_app.tsx")
    _touch(pages / "index.tsx")
    _touch(pages / "cart.tsx")
    _touch(pages / "checkout.tsx")

    routes, gaps = extract_pages_routes(tmp_path)
    by_path = {r.url_path: r for r in routes}
    assert set(by_path) == {"/", "/cart", "/checkout"}
    assert by_path["/cart"].layout == "pages/_app.tsx"
    assert not gaps


def test_next_dynamic_matching_and_templates() -> None:
    known = {"/tools", "/tools/[id]", "/docs/[...slug]", "/guides/[[...slug]]"}
    assert normalize_url_path("/cart/?tab=1#x") == "/cart"
    assert match_next_route("/tools/tool_123", known) == "/tools/[id]"
    assert match_next_route("/docs/a/b", known) == "/docs/[...slug]"
    assert match_next_route("/guides", known) == "/guides/[[...slug]]"
    assert match_next_route("/missing/x/y/z", known) is None
    assert soften_template_to("/tools/${id}", known) == "/tools/[id]"
    assert soften_template_to("/docs/${a}/${b}", known) == "/docs/[...slug]"
    assert soften_template_to("/missing/${id}", known) is None


def test_extract_nav_link_router_redirect_and_custom_href(tmp_path: Path) -> None:
    _app_tree(tmp_path)
    app = tmp_path / "app"
    _touch(app / "checkout" / "page.tsx")
    _touch(
        app / "cart" / "page.tsx",
        'import Link from "next/link";\n'
        'import { redirect, useRouter } from "next/navigation";\n'
        "export default function Cart({ id }: { id: string }) {\n"
        "  const router = useRouter();\n"
        "  const go = () => {\n"
        '    router.push("/checkout/");\n'
        '    router.replace({ pathname: "/tools" });\n'
        '    redirect("/about");\n'
        "  };\n"
        "  return (\n"
        "    <div>\n"
        '      <Link href="/">Home</Link>\n'
        '      <Link href={`/tools/${id}`}>Tool</Link>\n'
        '      <Link href={"/docs/a/b"}>Docs</Link>\n'
        '      <Link href="https://example.com">External</Link>\n'
        '      <a href="/guides/">Guides</a>\n'
        '      <NavRow href="/tools/" label="Tools" />\n'
        "    </div>\n"
        "  );\n"
        "}\n",
    )
    graph = NextExtractor().extract(
        tmp_path,
        FrameworkDetection(
            framework="next",
            routing_style="file-based",
            confidence="high",
            signals=["dependency: next"],
        ),
    )
    targets = {(edge.from_path, edge.to_path, edge.kind) for edge in graph.edges}

    assert ("/cart", "/", "link") in targets
    assert ("/cart", "/tools/[id]", "link") in targets
    assert ("/cart", "/docs/[...slug]", "link") in targets
    assert ("/cart", "/guides/[[...slug]]", "anchor") in targets
    assert ("/cart", "/tools", "link") in targets
    assert ("/cart", "/checkout", "navigate") in targets
    assert ("/cart", "/tools", "navigate") in targets
    assert ("/cart", "/about", "redirect") in targets
    assert not any(edge.to_path.startswith("http") for edge in graph.edges)
    assert not any("nav target not in route tree" in gap.message for gap in graph.gaps)

    journeys = build_journeys(graph)
    assert graph.meta["dynamic_form"] == "next"
    assert any(path.steps[0] == "/" for path in journeys)


def test_extract_nav_from_parse_aliases_and_unresolved_gap(tmp_path: Path) -> None:
    src = tmp_path / "nav.tsx"
    src.write_text(
        'import NextLink from "next/link";\n'
        'import { redirect as go } from "next/navigation";\n'
        "export function Nav({ dynamic }: { dynamic: string }) {\n"
        "  return (\n"
        "    <div>\n"
        '      <NextLink href="/about">About</NextLink>\n'
        '      <NextLink href={dynamic}>Dynamic</NextLink>\n'
        '      <button onClick={() => go("/tools")}>Tools</button>\n'
        "    </div>\n"
        "  );\n"
        "}\n",
        encoding="utf-8",
    )
    parsed = parse_js_ts(src)
    edges, gaps = extract_nav_from_parse(parsed, "nav.tsx", "/")
    targets = {(edge.to_path, edge.kind) for edge in edges}
    assert ("/about", "link") in targets
    assert ("/tools", "redirect") in targets
    assert any("dynamic NextLink href unresolved" in gap.message for gap in gaps)


def test_nav_config_array_and_custom_component_prop(tmp_path: Path) -> None:
    _app_tree(tmp_path)
    app = tmp_path / "app"
    _touch(
        app / "cart" / "page.tsx",
        "const nav = [\n"
        '  { label: "Tools", href: "/tools" },\n'
        '  { label: "Missing", href: "/missing" },\n'
        "];\n"
        "export default function Cart() {\n"
        '  return <div><NavRow href="/about/" /><a href="#section">In page</a></div>;\n'
        "}\n",
    )
    graph = NextExtractor().extract(
        tmp_path,
        FrameworkDetection(
            framework="next", routing_style="file-based", confidence="high", signals=[]
        ),
    )
    targets = {(edge.to_path, edge.kind) for edge in graph.edges}
    assert ("/tools", "nav_config") in targets
    assert ("/missing", "nav_config") in targets
    assert ("/about", "link") in targets
    assert not any(edge.to_path == "#section" for edge in graph.edges)
    assert any("nav target not in route tree: /missing" in gap.message for gap in graph.gaps)


def test_tsconfig_alias_and_function_return_href_resolution(tmp_path: Path) -> None:
    _package(tmp_path)
    _touch(
        tmp_path / "tsconfig.json",
        '{\n  // Next default alias\n  "compilerOptions": {\n'
        '    "baseUrl": ".",\n'
        '    "paths": { "@/*": ["./*"] },\n'
        "  },\n}\n",
    )
    app = tmp_path / "app"
    _touch(app / "layout.tsx")
    _touch(
        app / "evaluate" / "page.tsx",
        'import Link from "next/link";\n'
        'import { evaluateSuiteHref } from "@/lib/evaluate/evaluate-routes";\n'
        "export default function Evaluate({ suiteId }: { suiteId: string }) {\n"
        '  return <Link href={evaluateSuiteHref(suiteId)}>Suite</Link>;\n'
        "}\n",
    )
    _touch(app / "evaluate" / "suite" / "page.tsx")
    _touch(
        tmp_path / "lib" / "evaluate" / "evaluate-routes.ts",
        "export function evaluateSuiteHref(suiteId: string): string {\n"
        "  return `/evaluate/suite?suiteId=${encodeURIComponent(suiteId)}`;\n"
        "}\n",
    )
    base, aliases = load_path_aliases(tmp_path)
    assert base == tmp_path.resolve()
    assert resolve_next_module(
        tmp_path, "app/evaluate/page.tsx", "@/lib/evaluate/evaluate-routes", base=base, aliases=aliases
    ) == "lib/evaluate/evaluate-routes.ts"

    graph = NextExtractor().extract(
        tmp_path,
        FrameworkDetection(
            framework="next", routing_style="file-based", confidence="high", signals=[]
        ),
    )
    edges = {(e.from_path, e.to_path, e.kind) for e in graph.edges}
    assert ("/evaluate", "/evaluate/suite", "link") in edges
    assert not any("nav target not in route tree" in g.message for g in graph.gaps)


def test_conditional_href_expression_emits_both_targets(tmp_path: Path) -> None:
    _app_tree(tmp_path)
    app = tmp_path / "app"
    _touch(
        app / "tools" / "page.tsx",
        "export default function Tools({ ok }: { ok: boolean }) {\n"
        '  return <Link href={ok ? "/cart" : "/about"}>Go</Link>;\n'
        "}\n",
    )
    edges, gaps = extract_navigation(tmp_path, extract_app_routes(tmp_path)[0])
    targets = {e.to_path for e in edges if e.source_file == "app/tools/page.tsx"}
    assert targets >= {"/cart", "/about"}
    assert not any("dynamic Link" in gap.message for gap in gaps)
