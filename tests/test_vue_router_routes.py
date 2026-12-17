"""Vue Router route-table + Vue SFC navigation extraction tests."""

from __future__ import annotations

from pathlib import Path

import pytest

from rhumb.framework import FrameworkDetection
from rhumb.journeys.paths import build_journeys
from rhumb.journeys.parse_js import parse_js_ts
from rhumb.journeys.vue_router import (
    VueRouterExtractor,
    extract_navigation,
    extract_nav_from_parse,
    extract_route_data,
    extract_routes,
    extract_script_blocks,
    extract_template_block,
    join_route_paths,
    match_route_pattern,
    normalize_url_path,
    resolve_module_path,
    soften_template_to,
)


def _touch(path: Path, body: str = "<template><div /></template>\n") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")


def _fixture(tmp: Path) -> Path:
    _touch(
        tmp / "package.json",
        '{"name":"vue-sample","dependencies":{"vue":"3.5.0","vue-router":"4.5.0"}}\n',
    )
    _touch(
        tmp / "tsconfig.json",
        '{\n  "compilerOptions": {\n    "baseUrl": ".",\n'
        '    "paths": { "@/*": ["./src/*"] }\n  }\n}\n',
    )
    for view in (
        "Home",
        "About",
        "User",
        "Docs",
        "AdminLayout",
        "AdminHome",
        "AdminUsers",
        "Tools",
        "Terms",
    ):
        _touch(tmp / "src" / "views" / f"{view}.vue")
    _touch(
        tmp / "src" / "router" / "index.ts",
        'import { createRouter, createWebHistory } from "vue-router";\n'
        'import Home from "@/views/Home.vue";\n'
        'import About from "@/views/About.vue";\n'
        'import User from "@/views/User.vue";\n'
        'import Docs from "@/views/Docs.vue";\n'
        'import AdminLayout from "@/views/AdminLayout.vue";\n'
        'import AdminHome from "@/views/AdminHome.vue";\n'
        'import AdminUsers from "@/views/AdminUsers.vue";\n'
        'import Tools from "@/views/Tools.vue";\n'
        'import Terms from "@/views/Terms.vue";\n'
        "const routes = [\n"
        "  { path: '/', name: 'home', component: Home },\n"
        "  { path: '/about', name: 'about', component: () => import('@/views/About.vue') },\n"
        "  { path: '/users/:id', name: 'user', component: User, props: true },\n"
        "  { path: '/docs/:pathMatch(.*)*', name: 'docs', component: Docs },\n"
        "  { path: '/tools', name: 'tools', component: Tools },\n"
        "  { path: '/terms', name: 'terms', component: Terms },\n"
        "  { path: '/admin', component: AdminLayout, children: [\n"
        "      { path: '', name: 'admin-home', component: AdminHome },\n"
        "      { path: 'users', name: 'admin-users', component: AdminUsers },\n"
        "    ] },\n"
        "  { path: '/old', redirect: '/about' },\n"
        "  { path: '/legacy', redirect: { name: 'about' } },\n"
        "  { path: '/alias', alias: '/alias-path', component: About },\n"
        "];\n"
        "const router = createRouter({ history: createWebHistory(), routes });\n"
        "export default router;\n",
    )
    return tmp


def test_join_and_normalize_paths() -> None:
    assert normalize_url_path("/about/?tab=1#x") == "/about"
    assert join_route_paths("/admin", "users") == "/admin/users"
    assert join_route_paths("/admin", "") == "/admin"
    assert join_route_paths("/admin", "/absolute") == "/absolute"
    assert join_route_paths("/", "/") == "/"


def test_resolve_module_path_relative_and_alias(tmp_path: Path) -> None:
    _fixture(tmp_path)
    assert resolve_module_path(tmp_path, "src/router/index.ts", "@/views/About.vue") == (
        "src/views/About.vue"
    )
    assert resolve_module_path(
        tmp_path, "src/router/index.ts", "../views/Home.vue"
    ) == "src/views/Home.vue"
    assert resolve_module_path(tmp_path, "src/router/index.ts", "@/views/Missing.vue") is None


def test_extract_routes_from_vue_router_config(tmp_path: Path) -> None:
    _fixture(tmp_path)
    routes, gaps, meta = extract_routes(tmp_path)
    by_path = {route.url_path: route for route in routes}

    assert meta["route_source"] == "config_ast"
    assert meta["dynamic_form"] == "vue"
    assert {"/", "/about", "/users/:id", "/docs/:pathMatch(.*)*"} <= set(by_path)
    assert "/" in by_path
    assert "/about" in by_path and by_path["/about"].component == "src/views/About.vue"
    assert by_path["/users/:id"].confidence.value == "medium"
    assert by_path["/users/:id"].component == "src/views/User.vue"
    assert by_path["/docs/:pathMatch(.*)*"].is_wildcard
    assert "/admin" in by_path
    assert by_path["/admin"].component == "src/views/AdminHome.vue"
    assert by_path["/admin"].layout == "src/views/AdminLayout.vue"
    assert "/admin/users" in by_path
    assert by_path["/admin/users"].layout == "src/views/AdminLayout.vue"
    assert by_path["/admin/users"].component == "src/views/AdminUsers.vue"
    assert "/old" in by_path and "/legacy" in by_path
    assert "/alias-path" in by_path
    assert by_path["/"].is_index
    assert not any(g.message.startswith("duplicate URL") for g in gaps)

    data = extract_route_data(tmp_path)
    assert data.names["about"] == "/about"
    assert data.names["user"] == "/users/:id"
    assert data.names["admin-users"] == "/admin/users"
    assert ("/old", "path", "/about") in [
        (frm, kind, value) for frm, kind, value, _src, _line in data.redirects
    ]
    assert ("/legacy", "name", "about") in [
        (frm, kind, value) for frm, kind, value, _src, _line in data.redirects
    ]


def test_extract_routes_follows_imported_spread_module(tmp_path: Path) -> None:
    _fixture(tmp_path)
    _touch(
        tmp_path / "src" / "router" / "admin-routes.ts",
        "export const adminRoutes = [\n"
        "  { path: '/admin/audit', name: 'audit', component: () => import('@/views/Terms.vue') },\n"
        "];\n",
    )
    _touch(
        tmp_path / "src" / "router" / "index.ts",
        'import { createRouter, createWebHistory } from "vue-router";\n'
        'import { adminRoutes } from "./admin-routes";\n'
        "const routes = [\n"
        "  { path: '/', name: 'home', component: { template: '<div />' } },\n"
        "  ...adminRoutes,\n"
        "];\n"
        "export default createRouter({ history: createWebHistory(), routes });\n",
    )
    routes, gaps, _ = extract_routes(tmp_path)
    urls = {route.url_path for route in routes}
    assert {"/", "/admin/audit"} <= urls
    assert not any("unresolved route module" in g.message for g in gaps)


def test_dynamic_matching_and_templates() -> None:
    known = {"/users/:id", "/docs/:pathMatch(.*)*", "/about"}
    assert normalize_url_path("/about/?x=1") == "/about"
    assert match_route_pattern("/users/123", known) == "/users/:id"
    assert match_route_pattern("/docs/a/b", known) == "/docs/:pathMatch(.*)*"
    assert match_route_pattern("/missing/a/b", known) is None
    assert soften_template_to("/users/${id}", known) == "/users/:id"
    assert soften_template_to("/docs/${a}/${b}", known) == "/docs/:pathMatch(.*)*"
    assert soften_template_to("/missing/${id}", known) is None


def test_sfc_template_and_script_navigation(tmp_path: Path) -> None:
    _fixture(tmp_path)
    _touch(
        tmp_path / "src" / "views" / "Home.vue",
        """<template>
  <div>
    <router-link to="/about">About</router-link>
    <RouterLink :to="{ name: 'user' }">User</RouterLink>
    <RouterLink :to="`/users/${id}`">Template</RouterLink>
    <RouterLink :to="'/docs/intro'">Docs</RouterLink>
    <a href="/terms">Terms</a>
    <a :href="external">External</a>
    <AppLink href="/tools/" />
  </div>
</template>

<script setup lang="ts">
import { useRouter } from "vue-router";
const router = useRouter();
const id = "42";
function go() {
  router.push("/about");
  router.replace({ name: "admin-users" });
  router.push({ path: "/tools", query: { tab: "1" } });
  router.push(`/users/${id}`);
  router.push("/missing");
}
</script>
""",
    )
    graph = VueRouterExtractor().extract(
        tmp_path,
        FrameworkDetection(
            framework="vue-router",
            routing_style="config",
            confidence="high",
            signals=["dependency: vue-router"],
        ),
    )
    targets = {(edge.from_path, edge.to_path, edge.kind) for edge in graph.edges}

    assert ("/", "/about", "link") in targets
    assert ("/", "/users/:id", "link") in targets
    assert ("/", "/docs/:pathMatch(.*)*", "link") in targets
    assert ("/", "/terms", "anchor") in targets
    assert ("/", "/tools", "link") in targets
    assert ("/", "/about", "navigate") in targets
    assert ("/", "/admin/users", "navigate") in targets
    assert ("/", "/tools", "navigate") in targets
    assert ("/", "/users/:id", "navigate") in targets
    assert not any(edge.to_path.startswith("http") for edge in graph.edges)
    assert any("nav target not in route tree: /missing" in gap.message for gap in graph.gaps)
    assert any(edge.kind == "redirect" and edge.to_path == "/about" for edge in graph.edges)
    assert any(
        edge.kind == "redirect" and edge.from_path == "/legacy" and edge.to_path == "/about"
        for edge in graph.edges
    )

    journeys = build_journeys(graph)
    assert graph.meta["dynamic_form"] == "vue"
    assert any(path.steps[0] == "/" for path in journeys)


def test_route_names_and_object_push_resolution(tmp_path: Path) -> None:
    _fixture(tmp_path)
    _touch(
        tmp_path / "src" / "views" / "Tools.vue",
        """<template>
  <button @click="go">Go</button>
</template>
<script setup>
import { useRouter } from "vue-router";
const router = useRouter();
const target = { name: "about" };
const go = () => {
  router.push(target);
  router.push({ path: "/admin/users?tab=1" });
};
</script>
""",
    )
    src = tmp_path / "src" / "views" / "Tools.vue"
    text = src.read_text(encoding="utf-8")
    template = extract_template_block(text)
    assert template is not None and "button" in template[0]
    scripts = extract_script_blocks(text)
    assert len(scripts) == 1
    body = scripts[0][1]
    parsed = parse_js_ts(Path("__vue_script__.js"), source=body)
    edges, gaps = extract_nav_from_parse(
        parsed,
        "src/views/Tools.vue",
        "/tools",
        project_dir=tmp_path,
        route_names={"about": "/about"},
    )
    targets = {edge.to_path for edge in edges}
    assert "/about" in targets
    assert not gaps


def test_conditional_and_local_const_targets(tmp_path: Path) -> None:
    _fixture(tmp_path)
    src = tmp_path / "src" / "views" / "Tools.vue"
    src.write_text(
        """<template><div /></template>
<script setup>
import { useRouter } from "vue-router";
const router = useRouter();
const next = "/users/123";
function go(ok) {
  router.push(next);
  router.replace(ok ? "/about" : { name: "admin-users" });
}
</script>
""",
        encoding="utf-8",
    )
    edges, gaps = extract_navigation(tmp_path, extract_routes(tmp_path)[0])
    targets = {(edge.from_path, edge.to_path, edge.kind) for edge in edges}
    assert ("/tools", "/users/:id", "navigate") in targets
    assert ("/tools", "/about", "navigate") in targets
    assert ("/tools", "/admin/users", "navigate") in targets
    assert not any("dynamic router" in g.message for g in gaps)


def test_duplicate_url_and_missing_config_gaps(tmp_path: Path) -> None:
    _touch(
        tmp_path / "package.json",
        '{"dependencies":{"vue-router":"4.5.0"}}\n',
    )
    routes, gaps, _ = extract_routes(tmp_path)
    assert routes == []
    assert any("no vue-router route config" in g.message for g in gaps)

    _touch(
        tmp_path / "src" / "router" / "index.ts",
        'import { createRouter, createWebHistory } from "vue-router";\n'
        "const routes = [\n"
        "  { path: '/dup', component: { template: '<div />' } },\n"
        "  { path: '/dup', component: { template: '<span />' } },\n"
        "];\n"
        "export default createRouter({ history: createWebHistory(), routes });\n",
    )
    routes, gaps, _ = extract_routes(tmp_path)
    assert [r.url_path for r in routes] == ["/dup"]
    assert any("duplicate URL /dup" in g.message for g in gaps)
