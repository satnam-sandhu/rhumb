"""Angular Routes table + template/router navigation extraction tests."""

from __future__ import annotations

from pathlib import Path

from rhumb.framework import FrameworkDetection
from rhumb.journeys.angular import (
    AngularExtractor,
    extract_navigation,
    extract_nav_from_parse,
    extract_route_data,
    extract_routes,
    extract_template_navigation,
    join_route_paths,
    match_route_pattern,
    normalize_url_path,
    resolve_module_path,
    soften_template_to,
)
from rhumb.journeys.parse_js import parse_js_ts
from rhumb.journeys.paths import build_journeys


def _touch(path: Path, body: str = "export class Component {}\n") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")


def _fixture(tmp: Path) -> Path:
    _touch(
        tmp / "package.json",
        '{"name":"ng-sample","dependencies":{"@angular/core":"19.0.0","@angular/router":"19.0.0"}}\n',
    )
    _touch(
        tmp / "tsconfig.json",
        '{\n  "compilerOptions": {\n    "baseUrl": ".",\n'
        '    "paths": { "@app/*": ["./src/app/*"] }\n  }\n}\n',
    )
    for comp in (
        "HomeComponent",
        "AboutComponent",
        "UserComponent",
        "AdminLayoutComponent",
        "AdminHomeComponent",
        "AdminUsersComponent",
        "LazyComponent",
        "TermsComponent",
    ):
        _touch(tmp / "src" / "app" / "pages" / f"{comp}.ts")
    _touch(
        tmp / "src" / "app" / "app.routes.ts",
        'import { Routes } from "@angular/router";\n'
        'import { HomeComponent } from "./pages/HomeComponent";\n'
        'import { AboutComponent } from "./pages/AboutComponent";\n'
        'import { UserComponent } from "./pages/UserComponent";\n'
        'import { AdminLayoutComponent } from "./pages/AdminLayoutComponent";\n'
        'import { AdminHomeComponent } from "./pages/AdminHomeComponent";\n'
        'import { AdminUsersComponent } from "./pages/AdminUsersComponent";\n'
        'import { TermsComponent } from "./pages/TermsComponent";\n'
        "export const routes: Routes = [\n"
        "  { path: '', component: HomeComponent },\n"
        "  { path: 'about', component: AboutComponent },\n"
        "  { path: 'users/:id', component: UserComponent },\n"
        "  { path: 'admin', component: AdminLayoutComponent, children: [\n"
        "      { path: '', component: AdminHomeComponent },\n"
        "      { path: 'users', component: AdminUsersComponent },\n"
        "    ] },\n"
        "  { path: 'lazy', loadComponent: () => import('./pages/LazyComponent').then(m => m.LazyComponent) },\n"
        "  { path: 'terms', component: TermsComponent },\n"
        "  { path: 'old', redirectTo: '/about', pathMatch: 'full' },\n"
        "  { path: '**', component: TermsComponent },\n"
        "];\n",
    )
    return tmp


def test_join_and_normalize_paths() -> None:
    assert normalize_url_path("/about/?tab=1#x") == "/about"
    assert join_route_paths("/admin", "users") == "/admin/users"
    assert join_route_paths("/admin", "") == "/admin"
    assert join_route_paths("/admin", "/absolute") == "/absolute"
    assert join_route_paths("/", "") == "/"


def test_resolve_module_path_relative_and_alias(tmp_path: Path) -> None:
    _fixture(tmp_path)
    assert resolve_module_path(
        tmp_path, "src/app/pages/HomeComponent.ts", "@app/pages/AboutComponent"
    ) == "src/app/pages/AboutComponent.ts"
    assert resolve_module_path(
        tmp_path, "src/app/app.routes.ts", "./pages/HomeComponent"
    ) == "src/app/pages/HomeComponent.ts"
    assert resolve_module_path(
        tmp_path, "src/app/app.routes.ts", "./pages/Missing"
    ) is None


def test_extract_routes_from_angular_routes_table(tmp_path: Path) -> None:
    _fixture(tmp_path)
    routes, gaps, meta = extract_routes(tmp_path)
    by_path = {route.url_path: route for route in routes}

    assert meta["route_source"] == "config_ast"
    assert meta["dynamic_form"] == "angular"
    assert "/" in by_path and by_path["/"].is_index
    assert by_path["/"].component == "src/app/pages/HomeComponent.ts"
    assert "/about" in by_path
    assert by_path["/about"].component == "src/app/pages/AboutComponent.ts"
    assert "/users/:id" in by_path
    assert by_path["/users/:id"].confidence.value == "medium"
    assert by_path["/users/:id"].component == "src/app/pages/UserComponent.ts"
    assert "/admin" in by_path
    assert by_path["/admin"].component == "src/app/pages/AdminHomeComponent.ts"
    assert by_path["/admin"].layout == "src/app/pages/AdminLayoutComponent.ts"
    assert "/admin/users" in by_path
    assert by_path["/admin/users"].layout == "src/app/pages/AdminLayoutComponent.ts"
    assert "/lazy" in by_path and by_path["/lazy"].component == "src/app/pages/LazyComponent.ts"
    assert "/old" in by_path
    assert by_path["/**"].is_wildcard
    assert not any(g.message.startswith("duplicate URL") for g in gaps)

    data = extract_route_data(tmp_path)
    assert any(
        frm == "/old" and target == "/about" for frm, target, _src, _line in data.redirects
    )


def test_router_module_and_provide_router_entries(tmp_path: Path) -> None:
    _touch(
        tmp_path / "package.json",
        '{"dependencies":{"@angular/router":"19.0.0"}}\n',
    )
    _touch(tmp_path / "src" / "app" / "home.component.ts")
    _touch(tmp_path / "src" / "app" / "about.component.ts")
    _touch(
        tmp_path / "src" / "app" / "app.routes.ts",
        'import { Routes } from "@angular/router";\n'
        'import { HomeComponent } from "./home.component";\n'
        "export const appRoutes: Routes = [{ path: '', component: HomeComponent }];\n",
    )
    _touch(
        tmp_path / "src" / "app" / "app.config.ts",
        'import { provideRouter } from "@angular/router";\n'
        'import { appRoutes } from "./app.routes";\n'
        "export const appConfig = { providers: [provideRouter(appRoutes)] };\n",
    )
    routes, gaps, meta = extract_routes(tmp_path)
    by_path = {route.url_path: route for route in routes}
    assert "/" in by_path
    assert by_path["/"].component == "src/app/home.component.ts"
    assert not any(g.message.startswith("duplicate URL") for g in gaps)

    _touch(
        tmp_path / "src" / "app" / "app.module.ts",
        'import { RouterModule, Routes } from "@angular/router";\n'
        "const appRoutes: Routes = [{ path: 'about', component: AboutComponent }];\n"
        "export const AppModule = { imports: [RouterModule.forRoot(appRoutes)] };\n",
    )
    _touch(tmp_path / "src" / "app" / "about.component.ts")
    routes, _gaps, _meta = extract_routes(tmp_path)
    assert {"/", "/about"} <= {route.url_path for route in routes}


def test_lazy_load_children_routes(tmp_path: Path) -> None:
    _touch(
        tmp_path / "package.json",
        '{"dependencies":{"@angular/router":"19.0.0"}}\n',
    )
    _touch(tmp_path / "src" / "app" / "home.component.ts")
    _touch(tmp_path / "src" / "app" / "admin" / "audit.component.ts")
    _touch(
        tmp_path / "src" / "app" / "admin" / "admin.routes.ts",
        'import { Routes } from "@angular/router";\n'
        'import { AuditComponent } from "./audit.component";\n'
        "export const adminRoutes: Routes = [\n"
        "  { path: 'audit', component: AuditComponent },\n"
        "  { path: '', redirectTo: 'audit', pathMatch: 'full' },\n"
        "];\n",
    )
    _touch(
        tmp_path / "src" / "app" / "app.routes.ts",
        'import { Routes } from "@angular/router";\n'
        'import { HomeComponent } from "./home.component";\n'
        "export const routes: Routes = [\n"
        "  { path: '', component: HomeComponent },\n"
        "  { path: 'admin', loadChildren: () => import('./admin/admin.routes').then(m => m.adminRoutes) },\n"
        "];\n",
    )
    routes, gaps, _meta = extract_routes(tmp_path)
    urls = {route.url_path for route in routes}
    assert {"/", "/admin/audit", "/admin"} <= urls
    assert not any("unresolved loadChildren" in g.message for g in gaps)


def test_dynamic_matching_and_templates() -> None:
    known = {"/users/:id", "/**", "/about"}
    assert match_route_pattern("/users/123", known) == "/users/:id"
    assert match_route_pattern("/unknown/a/b", known) == "/**"
    assert soften_template_to("/users/${id}", known) == "/users/:id"
    assert soften_template_to("/about", known) == "/about"
    assert soften_template_to("/missing/${id}", {"/users/:id"}) is None


def test_template_router_link_and_router_navigate(tmp_path: Path) -> None:
    _fixture(tmp_path)
    _touch(
        tmp_path / "src" / "app" / "pages" / "HomeComponent.ts",
        'import { Component, inject } from "@angular/core";\n'
        'import { Router } from "@angular/router";\n'
        "@Component({\n"
        "  selector: 'app-home',\n"
        "  template: `\n"
        "    <div>\n"
        '      <a routerLink="/about">About</a>\n'
        '      <a [routerLink]="[\'/users\', id]">User</a>\n'
        '      <a [routerLink]="[\'/terms\']">Terms</a>\n'
        '      <a href="/admin">Admin</a>\n'
        '      <a [routerLink]="dynamic">Dynamic</a>\n'
        "    </div>\n"
        "  `,\n"
        "})\n"
        "export class HomeComponent {\n"
        "  private router = inject(Router);\n"
        "  id = '42';\n"
        "  go() {\n"
        '    this.router.navigate(["/about"]);\n'
        '    this.router.navigateByUrl("/users/123?tab=1");\n'
        '    this.router.navigate(["/admin", "users"]);\n'
        '    this.router.navigate(["/missing"]);\n'
        "  }\n"
        "}\n",
    )
    _touch(
        tmp_path / "src" / "app" / "pages" / "AboutComponent.ts",
        'import { Component } from "@angular/core";\n'
        "@Component({\n"
        "  selector: 'app-about',\n"
        "  templateUrl: './about.component.html',\n"
        "})\n"
        "export class AboutComponent {}\n",
    )
    _touch(
        tmp_path / "src" / "app" / "pages" / "about.component.html",
        '<a routerLink="/terms">Terms</a>\n',
    )
    graph = AngularExtractor().extract(
        tmp_path,
        FrameworkDetection(
            framework="angular",
            routing_style="config",
            confidence="high",
            signals=["dependency: @angular/router"],
        ),
    )
    targets = {(edge.from_path, edge.to_path, edge.kind) for edge in graph.edges}
    assert ("/", "/about", "link") in targets
    assert ("/", "/users/:id", "link") in targets
    assert ("/", "/terms", "link") in targets
    assert ("/", "/admin", "anchor") in targets
    assert ("/", "/about", "navigate") in targets
    assert ("/", "/users/:id", "navigate") in targets
    assert ("/", "/admin/users", "navigate") in targets
    assert ("/about", "/terms", "link") in targets
    assert not any(edge.to_path.startswith("http") for edge in graph.edges)
    assert ("/", "/**", "navigate") in targets
    assert any("dynamic routerLink target unresolved" in g.message for g in graph.gaps)
    assert any(edge.kind == "redirect" and edge.from_path == "/old" for edge in graph.edges)

    journeys = build_journeys(graph)
    assert graph.meta["dynamic_form"] == "angular"
    assert any(path.steps[0] == "/" for path in journeys)


def test_nav_config_array_in_typescript(tmp_path: Path) -> None:
    _fixture(tmp_path)
    _touch(
        tmp_path / "src" / "app" / "nav.ts",
        "export const navItems = [\n"
        '  { label: "About", path: "/about" },\n'
        '  { label: "Missing", path: "/missing" },\n'
        "];\n",
    )
    src = tmp_path / "src" / "app" / "nav.ts"
    parsed = parse_js_ts(src)
    edges, gaps = extract_nav_from_parse(parsed, "src/app/nav.ts", None)
    targets = {(edge.to_path, edge.kind) for edge in edges}
    assert ("/about", "nav_config") in targets
    assert ("/missing", "nav_config") in targets
    assert not gaps

    graph = AngularExtractor().extract(
        tmp_path,
        FrameworkDetection(
            framework="angular", routing_style="config", confidence="high", signals=[]
        ),
    )
    assert any(
        edge.kind == "nav_config" and edge.to_path == "/**"
        for edge in graph.edges
    )
