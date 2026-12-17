"""Angular journey plugin — TypeScript ``Routes`` tables + template/router nav.

Route discovery:
- ``export const routes: Routes = [...]`` / any top-level route arrays in TS/JS
- ``RouterModule.forRoot(...)`` / ``RouterModule.forChild(...)`` and standalone
  ``provideRouter(...)`` entry points
- Nested ``children``, default ``path: ''`` children, ``redirectTo``,
  ``component``, async ``loadComponent`` and lazy ``loadChildren`` route modules
- ``:param`` and ``**`` wildcard routes; action arrays like ``['/user', id]``

Navigation:
- Angular component templates (inline ``template`` or external ``templateUrl``):
  ``routerLink`` / ``[routerLink]`` (static or bound), internal ``href``
- TypeScript: ``router.navigate(...)`` / ``router.navigateByUrl(...)``
- Static array nav config records (``{ label, path }``)

Unresolved dynamic targets and non-literal route paths become explicit gaps.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from rhumb.framework import FrameworkDetection, iter_files
from rhumb.journeys.parse_js import (
    JsParseResult,
    extract_import_bindings,
    extract_imports,
    find_exported_initializer,
    find_local_initializer,
    follow_export,
    node_text,
    parse_js_ts,
    string_literal_value,
)
from rhumb.journeys.route_files import (
    build_file_route_index,
    from_path_for_file,
)
from rhumb.journeys.types import (
    Confidence,
    JourneyGap,
    JourneyGraph,
    NavEdge,
    RouteNode,
    RouteSource,
)

SOURCE_EXTENSIONS = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs")
MODULE_EXTENSIONS = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs")
NAV_SCAN_MARKERS = (
    "router.navigate",
    "router.navigateByUrl",
    "navigate(",
    "navigateByUrl(",
    "routerLink",
    "[routerLink]",
    "href=",
    "label:",
)
TEMPLATE_NAV_MARKERS = ("routerLink", "routerlink", "href=")
ROUTER_METHODS = {"navigate", "navigateByUrl"}
_TAG_RE = re.compile(r"<(?P<tag>[A-Za-z][\w:.-]*)(?P<attrs>(?:\"[^\"]*\"|'[^']*'|[^>\"'])*?)/?>")
_ATTR_RE = re.compile(
    r"""(?P<name>[^\s=/>]+)(?:\s*=\s*(?P<quote>["'])(?P<value>.*?)(?P=quote))?""",
    re.S,
)
_INLINE_TEMPLATE_RE = re.compile(
    r"""template\s*:\s*(?P<q>`|'|")(?P<body>.*?)(?P=q)""",
    re.S,
)
_TEMPLATE_URL_RE = re.compile(
    r"""templateUrl\s*:\s*['"]([^'"]+)['"]""",
)
_ASSET_SUFFIXES = (
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".svg",
    ".ico",
    ".webp",
    ".css",
    ".js",
    ".mjs",
    ".map",
    ".woff",
    ".woff2",
    ".ttf",
    ".otf",
    ".mp4",
    ".webm",
    ".pdf",
)
_IDENTIFIER_TYPES = {
    "identifier",
    "shorthand_property_identifier",
    "shorthand_property_identifier_pattern",
}


@dataclass
class AngularRouteData:
    routes: list[RouteNode] = field(default_factory=list)
    gaps: list[JourneyGap] = field(default_factory=list)
    redirects: list[tuple[str, str, str, int]] = field(default_factory=list)
    meta: dict[str, str] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Module / URL helpers
# ---------------------------------------------------------------------------


def _rel_posix(path: Path, project_dir: Path) -> str:
    try:
        return str(path.resolve().relative_to(project_dir.resolve())).replace("\\", "/")
    except ValueError:
        return str(path)


def _strip_jsonc(text: str) -> str:
    out: list[str] = []
    i = 0
    in_string = False
    escape = False
    while i < len(text):
        ch = text[i]
        if in_string:
            out.append(ch)
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
            i += 1
            continue
        if ch == '"':
            in_string = True
            out.append(ch)
            i += 1
            continue
        if ch == "/" and i + 1 < len(text) and text[i + 1] == "/":
            while i < len(text) and text[i] not in "\r\n":
                i += 1
            continue
        if ch == "/" and i + 1 < len(text) and text[i + 1] == "*":
            i += 2
            while i + 1 < len(text) and not (text[i] == "*" and text[i + 1] == "/"):
                i += 1
            i += 2
            continue
        out.append(ch)
        i += 1
    return re.sub(r",\s*([}\]])", r"\1", "".join(out))


def load_path_aliases(project_dir: Path) -> tuple[Path, list[tuple[str, list[str]]]]:
    """Load tsconfig/jsconfig ``paths`` aliases for Angular component imports."""
    project_dir = project_dir.resolve()
    for name in ("tsconfig.json", "tsconfig.app.json", "jsconfig.json"):
        candidate = project_dir / name
        if not candidate.is_file():
            continue
        try:
            data = json.loads(_strip_jsonc(candidate.read_text(encoding="utf-8")))
        except (OSError, json.JSONDecodeError):
            continue
        options = data.get("compilerOptions") if isinstance(data, dict) else None
        if not isinstance(options, dict):
            continue
        base_url = options.get("baseUrl")
        base = (project_dir / base_url).resolve() if isinstance(base_url, str) else project_dir
        aliases: list[tuple[str, list[str]]] = []
        raw_paths = options.get("paths")
        if isinstance(raw_paths, dict):
            for pattern, targets in raw_paths.items():
                if isinstance(pattern, str) and isinstance(targets, list):
                    cleaned = [t for t in targets if isinstance(t, str)]
                    if cleaned:
                        aliases.append((pattern, cleaned))
        if aliases:
            return base, aliases
    return project_dir, [("@/*", ["src/*"])]


def _candidate_files(base: Path) -> list[Path]:
    if base.suffix and base.is_file():
        return [base]
    candidates: list[Path] = []
    if base.suffix:
        candidates.append(base)
    candidates.extend(Path(str(base) + ext) for ext in MODULE_EXTENSIONS)
    candidates.extend(base / f"index{ext}" for ext in MODULE_EXTENSIONS)
    return candidates


def resolve_module_path(
    project_dir: Path,
    source_file: Path | str,
    module: str,
    *,
    base: Path | None = None,
    aliases: list[tuple[str, list[str]]] | None = None,
) -> str | None:
    """Resolve relative or aliased TS/JS module specifier to an existing file."""
    project_dir = project_dir.resolve()
    src = Path(source_file)
    if module.startswith("."):
        base_path = (project_dir / src.parent / module).resolve()
        for candidate in _candidate_files(base_path):
            if candidate.is_file():
                return _rel_posix(candidate, project_dir)
        return None
    if aliases is None or base is None:
        base, aliases = load_path_aliases(project_dir)
    for pattern, targets in aliases:
        star = pattern.find("*")
        if star < 0:
            if module != pattern:
                continue
            matched = ""
        else:
            prefix, suffix = pattern[:star], pattern[star + 1 :]
            if not module.startswith(prefix) or not module.endswith(suffix):
                continue
            matched = module[len(prefix) : len(module) - len(suffix) if suffix else None]
        for target in targets:
            target_path = target.replace("*", matched) if "*" in target else target
            base_path = (base / target_path).resolve()
            for candidate in _candidate_files(base_path):
                if candidate.is_file():
                    return _rel_posix(candidate, project_dir)
    return None


def normalize_url_path(path: str) -> str:
    """Strip query/hash, collapse duplicate/trailing slashes (except root)."""
    path = path.split("?", 1)[0].split("#", 1)[0]
    path = re.sub(r"/{2,}", "/", path.strip())
    if not path.startswith("/"):
        path = "/" + path
    if len(path) > 1 and path.endswith("/"):
        path = path.rstrip("/")
    return path or "/"


def join_route_paths(parent_prefix: str, child_path: str | None) -> str:
    """Join Angular nested route paths; absolute child resets to root."""
    if child_path is None:
        return normalize_url_path(parent_prefix or "/")
    child = child_path.strip()
    if child.startswith("/"):
        return normalize_url_path(child)
    if not child or child == "/":
        return normalize_url_path(parent_prefix or "/")
    base = parent_prefix.rstrip("/") if parent_prefix and parent_prefix != "/" else ""
    return normalize_url_path(f"{base}/{child}")


def _is_wildcard_path(path: str) -> bool:
    return any(part == "**" for part in path.split("/") if part) or path.strip() == "**"


def _looks_external(value: str) -> bool:
    lowered = value.lower()
    return lowered.startswith(
        ("http://", "https://", "mailto:", "tel:", "javascript:", "data:", "//")
    )


def _route_confidence(path: str, wildcard: bool) -> Confidence:
    if wildcard or ":" in path:
        return Confidence.MEDIUM
    return Confidence.HIGH


def _is_dynamic_segment(part: str) -> bool:
    return part.startswith(":") or part == "**"


def _route_regex(route: str) -> re.Pattern[str]:
    parts = [part for part in route.strip("/").split("/") if part]
    body: list[str] = []
    for part in parts:
        if part == "**":
            body.append(r"(?:/.*)?")
        elif part.startswith(":"):
            body.append(r"/[^/]+")
        else:
            body.append("/" + re.escape(part))
    return re.compile("^" + "".join(body) + "/?$")


def match_route_pattern(target: str, known_routes: set[str]) -> str | None:
    """Map a concrete literal onto an Angular ``:param`` / ``**`` route."""
    if target in known_routes:
        return target
    target_parts = [part for part in target.strip("/").split("/") if part]
    best: str | None = None
    best_literals = -1
    ambiguous = False
    for route in known_routes:
        route_parts = [part for part in route.strip("/").split("/") if part]
        i = 0
        literals = 0
        matched = True
        for ri, route_part in enumerate(route_parts):
            if route_part == "**":
                if ri != len(route_parts) - 1:
                    matched = False
                    break
                i = len(target_parts)
                break
            if i >= len(target_parts):
                matched = False
                break
            target_part = target_parts[i]
            if route_part.startswith(":"):
                i += 1
                continue
            if route_part != target_part:
                matched = False
                break
            literals += 1
            i += 1
        if not matched or i != len(target_parts):
            continue
        if literals > best_literals:
            best = route
            best_literals = literals
            ambiguous = False
        elif literals == best_literals:
            ambiguous = True
    return None if ambiguous else best


def soften_template_to(raw: str, known_routes: set[str]) -> str | None:
    """Map template path ``/users/${id}`` → ``/users/:id`` when unique."""
    path = normalize_url_path(raw.split("?", 1)[0])
    if "${" not in path:
        return path
    matches = [
        route
        for route in known_routes
        if route != "*" and _route_regex(route).match(path)
    ]
    if not matches:
        return None
    matches.sort(
        key=lambda item: (
            -sum(1 for p in item.split("/") if p and not _is_dynamic_segment(p)),
            item,
        )
    )
    return matches[0]


# ---------------------------------------------------------------------------
# AST helpers
# ---------------------------------------------------------------------------


def _object_props(source_bytes: bytes, obj: Any) -> dict[str, Any]:
    props: dict[str, Any] = {}
    for child in obj.children:
        if child.type in {
            "shorthand_property_identifier",
            "shorthand_property_identifier_pattern",
        }:
            props[node_text(source_bytes, child)] = child
            continue
        if child.type != "pair":
            continue
        key: str | None = None
        value: Any = None
        for part in child.children:
            if part.type in {"property_identifier", "identifier", "string"} and key is None:
                key = (
                    string_literal_value(source_bytes, part)
                    if part.type == "string"
                    else node_text(source_bytes, part)
                )
            elif key is not None and value is None and part.type not in {":", ",", "comment"}:
                value = part
        if key is not None and value is not None:
            props[key] = value
    return props


def _first_call_arg(call: Any) -> Any | None:
    args = next((c for c in call.children if c.type == "arguments"), None)
    if args is None:
        return None
    for child in args.children:
        if child.type in {"(", ")", ","}:
            continue
        return child
    return None


def _call_args(call: Any) -> list[Any]:
    args = next((c for c in call.children if c.type == "arguments"), None)
    if args is None:
        return []
    return [c for c in args.children if c.type not in {"(", ")", ","}]


def _lazy_import_module(source_bytes: bytes, node: Any) -> str | None:
    found: str | None = None

    def walk(n: Any) -> None:
        nonlocal found
        if found is not None:
            return
        if n.type == "call_expression" and n.children:
            callee = n.children[0]
            if callee.type == "import" or (
                callee.type == "identifier" and node_text(source_bytes, callee) == "import"
            ):
                args = next((c for c in n.children if c.type == "arguments"), None)
                if args is not None:
                    for child in args.children:
                        if child.type == "string":
                            found = string_literal_value(source_bytes, child)
                            return
        for child in n.children:
            walk(child)

    walk(node)
    return found


def _then_export_name(source_bytes: bytes, node: Any) -> str | None:
    """Extract ``m.foo`` export name from ``import(...).then(m => m.foo)``."""
    text = node_text(source_bytes, node)
    match = re.search(
        r"\.then\s*\(\s*\(?\s*\w+\s*\)?\s*=>\s*\w+\.([A-Za-z_$][\w$]*)", text
    )
    return match.group(1) if match else None


def _static_string(
    source_bytes: bytes,
    node: Any | None,
    parsed: JsParseResult,
    project_dir: Path | None,
    source_file: str,
    aliases: list[tuple[str, list[str]]] | None,
    *,
    depth: int = 0,
) -> str | None:
    if node is None or depth > 6:
        return None
    if node.type == "string":
        return string_literal_value(source_bytes, node)
    if node.type == "template_string":
        raw = node_text(source_bytes, node)
        if len(raw) >= 2 and raw[0] == "`" and raw[-1] == "`":
            raw = raw[1:-1]
        return raw if "${" not in raw else None
    if node.type == "parenthesized_expression":
        inner = next((c for c in node.children if c.type not in {"(", ")"}), None)
        return _static_string(
            source_bytes, inner, parsed, project_dir, source_file, aliases, depth=depth + 1
        )
    if node.type in _IDENTIFIER_TYPES:
        name = node_text(source_bytes, node)
        local = find_local_initializer(parsed, name)
        if local is not None and local is not node:
            got = _static_string(
                source_bytes, local, parsed, project_dir, source_file, aliases, depth=depth + 1
            )
            if got is not None:
                return got
        if project_dir is None:
            return None
        binding = extract_import_bindings(parsed).get(name)
        imports = extract_imports(parsed)
        if binding is not None and binding.kind == "namespace":
            return None
        imported_name = (
            binding.imported
            if binding is not None and binding.kind == "named"
            else (None if binding is not None and binding.kind == "default" else name)
        )
        miss = follow_export(
            project_dir,
            Path(source_file),
            name,
            imports,
            resolve_file=lambda pdir, importer, mod: resolve_module_path(
                pdir, importer, mod, aliases=aliases
            ),
            imported_name=imported_name,
        )
        if miss.ok and miss.binding_node is not None and miss.parsed is not None:
            target_rel = (
                _rel_posix(miss.module_path, project_dir)
                if miss.module_path is not None
                else source_file
            )
            return _static_string(
                miss.parsed.source_bytes,
                miss.binding_node,
                miss.parsed,
                project_dir,
                target_rel,
                aliases,
                depth=depth + 1,
            )
    return None


def find_route_candidates(project_dir: Path) -> list[Path]:
    project_dir = project_dir.resolve()
    candidates: list[Path] = []
    for path in iter_files(project_dir):
        if path.suffix not in SOURCE_EXTENSIONS:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        has_router_import = "@angular/router" in text
        has_entry = (
            "RouterModule.forRoot" in text
            or "RouterModule.forChild" in text
            or "provideRouter(" in text
            or ".forRoot(" in text
            or ".forChild(" in text
        )
        has_route_shape = (
            "path:" in text
            and (
                "component:" in text
                or "loadComponent:" in text
                or "loadChildren:" in text
                or "redirectTo:" in text
            )
        )
        if has_entry or (has_router_import and (has_route_shape or "Routes" in text)):
            candidates.append(path)
    return sorted(candidates)


# ---------------------------------------------------------------------------
# Route table extraction
# ---------------------------------------------------------------------------


def _resolve_component(
    source_bytes: bytes,
    node: Any | None,
    parsed: JsParseResult,
    project_dir: Path,
    file_rel: str,
    imports: dict[str, str],
    aliases: list[tuple[str, list[str]]],
) -> str | None:
    if node is None:
        return None
    if node.type in _IDENTIFIER_TYPES:
        name = node_text(source_bytes, node)
        module = imports.get(name)
        if module:
            resolved = resolve_module_path(project_dir, file_rel, module, aliases=aliases)
            return resolved or module
        return name
    if node.type in {"arrow_function", "function_expression", "function_declaration"}:
        module = _lazy_import_module(source_bytes, node)
        if module:
            return resolve_module_path(project_dir, file_rel, module, aliases=aliases) or module
        return None
    if node.type == "call_expression":
        module = _lazy_import_module(source_bytes, node)
        if module:
            return resolve_module_path(project_dir, file_rel, module, aliases=aliases) or module
        args = _call_args(node)
        if args:
            return _resolve_component(
                source_bytes, args[0], parsed, project_dir, file_rel, imports, aliases
            )
        return None
    if node.type == "parenthesized_expression":
        inner = next((c for c in node.children if c.type not in {"(", ")"}), None)
        return _resolve_component(
            source_bytes, inner, parsed, project_dir, file_rel, imports, aliases
        )
    return None


def extract_route_data(project_dir: Path) -> AngularRouteData:
    project_dir = project_dir.resolve()
    data = AngularRouteData(
        meta={
            "route_source": "config_ast",
            "dynamic_form": "angular",
        }
    )
    base, aliases = load_path_aliases(project_dir)
    del base
    candidates = find_route_candidates(project_dir)
    data.meta["candidates"] = str(len(candidates))
    seen_urls: dict[str, str] = {}
    visited_arrays: set[tuple[str, int]] = set()
    lazy_loaded_files: set[str] = set()
    parsed_cache: dict[Path, JsParseResult] = {}

    def parse_cached(path: Path) -> JsParseResult:
        resolved = path.resolve()
        if resolved not in parsed_cache:
            parsed_cache[resolved] = parse_js_ts(resolved)
        return parsed_cache[resolved]

    def emit_route(
        url: str,
        *,
        component: str | None,
        source_file: str,
        source_line: int,
        is_index: bool,
        is_wildcard: bool,
        layout: str | None,
        confidence: Confidence,
    ) -> None:
        url = normalize_url_path(url)
        if url in seen_urls:
            data.gaps.append(
                JourneyGap(
                    message=(
                        f"duplicate URL {url}: {source_file} "
                        f"conflicts with {seen_urls[url]}"
                    ),
                    source_file=source_file,
                    source_line=source_line,
                    confidence=Confidence.MEDIUM,
                )
            )
            return
        seen_urls[url] = source_file
        data.routes.append(
            RouteNode(
                url_path=url,
                component=component,
                source_file=source_file,
                source_line=source_line,
                is_index=is_index,
                is_wildcard=is_wildcard,
                layout=layout,
                confidence=confidence,
                source=RouteSource.CONFIG_AST,
            )
        )

    def resolve_array_value(
        node: Any,
        *,
        parsed: JsParseResult,
        source_bytes: bytes,
        file_rel: str,
        imports: dict[str, str],
    ) -> tuple[Any | None, JsParseResult, str, dict[str, str]]:
        if node.type == "array":
            return node, parsed, file_rel, imports
        if node.type in _IDENTIFIER_TYPES:
            name = node_text(source_bytes, node)
            local = find_local_initializer(parsed, name)
            if local is None:
                local = find_exported_initializer(parsed, name)
            if local is not None:
                if local.type in {"array", "object"}:
                    return local, parsed, file_rel, imports
                if local.type == "identifier":
                    return resolve_array_value(
                        local,
                        parsed=parsed,
                        source_bytes=source_bytes,
                        file_rel=file_rel,
                        imports=imports,
                    )
            binding = extract_import_bindings(parsed).get(name)
            imported_name = (
                binding.imported
                if binding is not None and binding.kind == "named"
                else (None if binding is not None and binding.kind == "default" else name)
            )
            miss = follow_export(
                project_dir,
                Path(file_rel),
                name,
                imports,
                resolve_file=lambda pdir, importer, mod: resolve_module_path(
                    pdir, importer, mod, aliases=aliases
                ),
                imported_name=imported_name,
            )
            if miss.ok and miss.parsed is not None and miss.binding_node is not None:
                target_rel = (
                    _rel_posix(miss.module_path, project_dir)
                    if miss.module_path is not None
                    else file_rel
                )
                binding_node = miss.binding_node
                if binding_node.type == "identifier":
                    ident = node_text(miss.parsed.source_bytes, binding_node)
                    maybe = find_local_initializer(miss.parsed, ident)
                    if maybe is not None:
                        binding_node = maybe
                if binding_node.type in {"array", "object"}:
                    return (
                        binding_node,
                        miss.parsed,
                        target_rel,
                        extract_imports(miss.parsed),
                    )
        return None, parsed, file_rel, imports

    def array_has_default_child(
        source_bytes: bytes, array_node: Any
    ) -> bool:
        for child in array_node.children:
            if child.type != "object":
                continue
            props = _object_props(source_bytes, child)
            path_node = props.get("path")
            if path_node is not None and path_node.type == "string":
                if string_literal_value(source_bytes, path_node) == "":
                    return True
        return False

    def resolve_load_children(
        node: Any,
        *,
        parsed: JsParseResult,
        source_bytes: bytes,
        file_rel: str,
    ) -> tuple[Any | None, JsParseResult, str, dict[str, str], Any | None]:
        """Resolve lazy ``loadChildren`` to a route array, with location line."""
        if node is None:
            return None, parsed, file_rel, {}, None
        module = _lazy_import_module(source_bytes, node)
        export_name = _then_export_name(source_bytes, node)
        if module is None:
            raw = _static_string(
                source_bytes, node, parsed, project_dir, file_rel, aliases
            )
            if raw and "#" in raw:
                module, export_name = raw.split("#", 1)
            elif raw and raw.startswith("."):
                module = raw
        if not module:
            return None, parsed, file_rel, {}, node
        target = resolve_module_path(project_dir, file_rel, module, aliases=aliases)
        if target is None:
            return None, parsed, file_rel, {}, node
        lazy_loaded_files.add(target)
        target_parsed = parse_cached(project_dir / target)
        if not target_parsed.ok or target_parsed.root is None:
            return None, target_parsed, target, {}, node
        target_imports = extract_imports(target_parsed)
        if export_name:
            initializer = find_exported_initializer(target_parsed, export_name)
        else:
            # Legacy NgModule may register its routes via RouterModule.forChild.
            initializer = None
            found_call: Any | None = None

            def find_for_child(n: Any) -> None:
                nonlocal found_call
                if found_call is not None:
                    return
                if n.type == "call_expression" and n.children:
                    callee = n.children[0]
                    if callee.type == "member_expression":
                        text = node_text(target_parsed.source_bytes, callee)
                        if text.endswith(".forChild") or text.endswith(".forRoot"):
                            found_call = n
                            return
                for child in n.children:
                    find_for_child(child)

            find_for_child(target_parsed.root)
            if found_call is not None:
                arg = _first_call_arg(found_call)
                if arg is not None:
                    resolved = resolve_array_value(
                        arg,
                        parsed=target_parsed,
                        source_bytes=target_parsed.source_bytes,
                        file_rel=target,
                        imports=target_imports,
                    )
                    return resolved[0], resolved[1], resolved[2], resolved[3], node
        if initializer is not None:
            if initializer.type == "identifier":
                ident = node_text(target_parsed.source_bytes, initializer)
                maybe = find_local_initializer(target_parsed, ident)
                if maybe is not None:
                    initializer = maybe
            if initializer.type in {"array", "object"}:
                return (
                    initializer,
                    target_parsed,
                    target,
                    target_imports,
                    node,
                )
        # Fallback: any local const named routes / exported route array.
        for name in ("routes", "default"):
            maybe = (
                find_exported_initializer(target_parsed, None, default=True)
                if name == "default"
                else find_exported_initializer(target_parsed, name)
            )
            if maybe is not None and maybe.type in {"array", "object"}:
                return maybe, target_parsed, target, target_imports, node
        return None, target_parsed, target, target_imports, node

    def walk_route_array(
        array_node: Any,
        *,
        parent_prefix: str,
        layout: str | None,
        parsed: JsParseResult,
        source_bytes: bytes,
        file_rel: str,
        imports: dict[str, str],
    ) -> None:
        for child in array_node.children:
            if child.type == "object":
                walk_route_object(
                    child,
                    parent_prefix=parent_prefix,
                    layout=layout,
                    parsed=parsed,
                    source_bytes=source_bytes,
                    file_rel=file_rel,
                    imports=imports,
                )
            elif child.type == "spread_element":
                ident_node = next(
                    (c for c in child.children if c.type in _IDENTIFIER_TYPES), None
                )
                if ident_node is None:
                    data.gaps.append(
                        JourneyGap(
                            message="unresolved route spread (non-identifier)",
                            source_file=file_rel,
                            source_line=child.start_point[0] + 1,
                            confidence=Confidence.LOW,
                        )
                    )
                    continue
                target, target_parsed, target_rel, target_imports = resolve_array_value(
                    ident_node,
                    parsed=parsed,
                    source_bytes=source_bytes,
                    file_rel=file_rel,
                    imports=imports,
                )
                if target is None:
                    data.gaps.append(
                        JourneyGap(
                            message=f"unresolved route module {node_text(source_bytes, ident_node)}",
                            source_file=file_rel,
                            source_line=child.start_point[0] + 1,
                            confidence=Confidence.MEDIUM,
                        )
                    )
                    continue
                key = (target_rel, target.start_byte)
                if key in visited_arrays:
                    continue
                visited_arrays.add(key)
                if target.type == "array":
                    walk_route_array(
                        target,
                        parent_prefix=parent_prefix,
                        layout=layout,
                        parsed=target_parsed,
                        source_bytes=target_parsed.source_bytes,
                        file_rel=target_rel,
                        imports=target_imports,
                    )
                elif target.type == "object":
                    walk_route_object(
                        target,
                        parent_prefix=parent_prefix,
                        layout=layout,
                        parsed=target_parsed,
                        source_bytes=target_parsed.source_bytes,
                        file_rel=target_rel,
                        imports=target_imports,
                    )

    def walk_route_object(
        obj: Any,
        *,
        parent_prefix: str,
        layout: str | None,
        parsed: JsParseResult,
        source_bytes: bytes,
        file_rel: str,
        imports: dict[str, str],
    ) -> None:
        props = _object_props(source_bytes, obj)
        line = obj.start_point[0] + 1

        path_node = props.get("path")
        path: str | None = None
        path_dynamic = False
        if path_node is not None:
            path = _static_string(
                source_bytes, path_node, parsed, project_dir, file_rel, aliases
            )
            if path is None:
                path_dynamic = True
                if path_node.type == "template_string":
                    path = node_text(source_bytes, path_node).strip("`")
                data.gaps.append(
                    JourneyGap(
                        message="dynamic route path (non-literal)",
                        source_file=file_rel,
                        source_line=line,
                        confidence=Confidence.LOW,
                    )
                )

        component = _resolve_component(
            source_bytes,
            props.get("component") or props.get("loadComponent"),
            parsed,
            project_dir,
            file_rel,
            imports,
            aliases,
        )
        redirect_node = props.get("redirectTo")
        redirect_value: str | None = None
        if redirect_node is not None:
            redirect_value = _static_string(
                source_bytes, redirect_node, parsed, project_dir, file_rel, aliases
            )
            if redirect_value is None:
                data.gaps.append(
                    JourneyGap(
                        message="dynamic redirectTo (non-literal)",
                        source_file=file_rel,
                        source_line=line,
                        confidence=Confidence.LOW,
                    )
                )

        children_node = props.get("children")
        has_children = children_node is not None and children_node.type == "array"

        lazy_array = None
        lazy_parsed = parsed
        lazy_rel = file_rel
        lazy_imports = imports
        lazy_line: int | None = None
        if "loadChildren" in props:
            lazy_array, lazy_parsed, lazy_rel, lazy_imports, _ = resolve_load_children(
                props["loadChildren"],
                parsed=parsed,
                source_bytes=source_bytes,
                file_rel=file_rel,
            )
            lazy_line = line
            if lazy_array is None:
                data.gaps.append(
                    JourneyGap(
                        message="unresolved loadChildren module/export",
                        source_file=file_rel,
                        source_line=line,
                        confidence=Confidence.MEDIUM,
                    )
                )

        full = join_route_paths(parent_prefix or "/", path) if path is not None else parent_prefix or "/"
        wildcard = _is_wildcard_path(full)
        confidence = _route_confidence(full, wildcard)
        if path_dynamic:
            confidence = Confidence.LOW
        is_index = not has_children and lazy_array is None and (
            path == "" or path == "/" or full == "/"
        )

        has_lazy_children = lazy_array is not None
        if has_children or has_lazy_children:
            child_layout = component or layout
            child_prefix = full if path not in {None, ""} else (parent_prefix or "/")
            has_default_child = False
            if has_children:
                has_default_child = array_has_default_child(source_bytes, children_node)
            if has_lazy_children and lazy_array is not None:
                if lazy_array.type == "array":
                    has_default_child = has_default_child or array_has_default_child(
                        lazy_parsed.source_bytes, lazy_array
                    )
            if (
                path not in {None, ""}
                and not has_default_child
                and (component is not None or redirect_value is not None)
            ):
                emit_route(
                    full,
                    component=component,
                    source_file=file_rel,
                    source_line=line,
                    is_index=is_index,
                    is_wildcard=wildcard,
                    layout=layout,
                    confidence=confidence,
                )
            if redirect_value is not None and path is not None:
                target = (
                    normalize_url_path(redirect_value)
                    if redirect_value.startswith("/")
                    else join_route_paths(parent_prefix or "/", redirect_value)
                )
                data.redirects.append(
                    (normalize_url_path(full), target, file_rel, line)
                )
            if has_children:
                walk_route_array(
                    children_node,
                    parent_prefix=child_prefix,
                    layout=child_layout,
                    parsed=parsed,
                    source_bytes=source_bytes,
                    file_rel=file_rel,
                    imports=imports,
                )
            if has_lazy_children and lazy_array is not None:
                if lazy_array.type == "array":
                    walk_route_array(
                        lazy_array,
                        parent_prefix=child_prefix,
                        layout=child_layout,
                        parsed=lazy_parsed,
                        source_bytes=lazy_parsed.source_bytes,
                        file_rel=lazy_rel,
                        imports=lazy_imports,
                    )
                elif lazy_array.type == "object":
                    walk_route_object(
                        lazy_array,
                        parent_prefix=child_prefix,
                        layout=child_layout,
                        parsed=lazy_parsed,
                        source_bytes=lazy_parsed.source_bytes,
                        file_rel=lazy_rel,
                        imports=lazy_imports,
                    )
            return

        if path is None and component is None and redirect_value is None:
            return

        emit_route(
            full,
            component=component,
            source_file=file_rel,
            source_line=line,
            is_index=is_index,
            is_wildcard=wildcard,
            layout=layout,
            confidence=confidence,
        )
        if redirect_value is not None and path is not None:
            target = (
                normalize_url_path(redirect_value)
                if redirect_value.startswith("/")
                else join_route_paths(parent_prefix or "/", redirect_value)
            )
            data.redirects.append((normalize_url_path(full), target, file_rel, line))

    def walk_root_array(
        target: Any,
        target_parsed: JsParseResult,
        target_rel: str,
        target_imports: dict[str, str],
        parent_prefix: str = "/",
    ) -> None:
        if target is None:
            return
        key = (target_rel, target.start_byte)
        if key in visited_arrays:
            return
        visited_arrays.add(key)
        if target.type == "array":
            walk_route_array(
                target,
                parent_prefix=parent_prefix,
                layout=None,
                parsed=target_parsed,
                source_bytes=target_parsed.source_bytes,
                file_rel=target_rel,
                imports=target_imports,
            )
        elif target.type == "object":
            walk_route_object(
                target,
                parent_prefix=parent_prefix,
                layout=None,
                parsed=target_parsed,
                source_bytes=target_parsed.source_bytes,
                file_rel=target_rel,
                imports=target_imports,
            )

    parsed_candidates: list[tuple[Path, str, JsParseResult, dict[str, str], bool]] = []
    for candidate in candidates:
        parsed = parse_cached(candidate)
        file_rel = _rel_posix(candidate, project_dir)
        if not parsed.ok or parsed.root is None:
            data.gaps.append(
                JourneyGap(
                    message=f"route config parse failed for {file_rel}: {parsed.detail}",
                    source_file=file_rel,
                    confidence=Confidence.LOW,
                )
            )
            continue
        source_bytes = parsed.source_bytes
        imports = extract_imports(parsed)
        found_entry = False

        def handle_call(node: Any) -> None:
            nonlocal found_entry
            if node.type != "call_expression" or not node.children:
                return
            callee = node.children[0]
            is_entry = False
            if callee.type == "identifier":
                if node_text(source_bytes, callee) == "provideRouter":
                    is_entry = True
            elif callee.type == "member_expression":
                text = node_text(source_bytes, callee)
                if text.endswith(".forRoot") or text.endswith(".forChild"):
                    is_entry = True
            if not is_entry:
                return
            found_entry = True
            arg = _first_call_arg(node)
            if arg is None:
                data.gaps.append(
                    JourneyGap(
                        message="router route registration has no routes argument",
                        source_file=file_rel,
                        source_line=node.start_point[0] + 1,
                        confidence=Confidence.MEDIUM,
                    )
                )
                return
            target, target_parsed, target_rel, target_imports = resolve_array_value(
                arg,
                parsed=parsed,
                source_bytes=source_bytes,
                file_rel=file_rel,
                imports=imports,
            )
            if target is None:
                data.gaps.append(
                    JourneyGap(
                        message="router routes argument is not a static array",
                        source_file=file_rel,
                        source_line=node.start_point[0] + 1,
                        confidence=Confidence.MEDIUM,
                    )
                )
                return
            walk_root_array(target, target_parsed, target_rel, target_imports)

        def walk_ast(node: Any) -> None:
            handle_call(node)
            for child in node.children:
                walk_ast(child)

        walk_ast(parsed.root)
        parsed_candidates.append((candidate, file_rel, parsed, imports, found_entry))

    # Second pass: standalone exported route arrays that were not loaded by a
    # RouterModule/provideRouter entry or by a lazy loadChildren module.
    for _candidate, file_rel, parsed, imports, found_entry in parsed_candidates:
        if found_entry or file_rel in lazy_loaded_files:
            continue
        source_bytes = parsed.source_bytes
        processed_any = False
        for name in ("routes", "appRoutes", "APP_ROUTES"):
            node = find_exported_initializer(parsed, name)
            if node is not None and node.type in {"array", "object"}:
                walk_root_array(node, parsed, file_rel, imports)
                processed_any = True
        if not processed_any:
            default_init = find_exported_initializer(parsed, None, default=True)
            if default_init is not None and default_init.type in {"array", "object"}:
                walk_root_array(default_init, parsed, file_rel, imports)
                processed_any = True
        if not processed_any:
            for child in parsed.root.children:
                decl = child
                if decl.type == "export_statement":
                    decl = decl.child_by_field_name("declaration") or decl
                if decl.type not in {"lexical_declaration", "variable_declaration"}:
                    continue
                for part in decl.children:
                    if part.type != "variable_declarator":
                        continue
                    ident = part.child_by_field_name("name")
                    name = node_text(source_bytes, ident) if ident is not None else ""
                    raw_decl = node_text(source_bytes, part)
                    if "route" not in name.lower() and "Routes" not in raw_decl:
                        continue
                    init = next(
                        (c for c in part.children if c.type in {"array", "object"}),
                        None,
                    )
                    if init is not None:
                        walk_root_array(init, parsed, file_rel, imports)

    if not candidates:
        data.gaps.append(
            JourneyGap(
                message="no Angular route config found",
                confidence=Confidence.LOW,
            )
        )
    elif not data.routes:
        data.gaps.append(
            JourneyGap(
                message="no static Angular routes found",
                confidence=Confidence.LOW,
            )
        )
    return data


def extract_routes(
    project_dir: Path,
) -> tuple[list[RouteNode], list[JourneyGap], dict[str, str]]:
    data = extract_route_data(project_dir)
    return data.routes, data.gaps, data.meta


# ---------------------------------------------------------------------------
# Navigation expression resolution
# ---------------------------------------------------------------------------


def _function_return_nodes(source_bytes: bytes, func: Any) -> list[Any]:
    if func.type == "arrow_function":
        body = func.child_by_field_name("body")
        if body is None:
            children = [c for c in func.children if c.type not in {"(", ")", "=>"}]
            body = children[-1] if children else None
        if body is None:
            return []
        if body.type != "statement_block":
            return [body]
    else:
        body = func.child_by_field_name("body")
        if body is None:
            body = next((c for c in func.children if c.type == "statement_block"), None)
        if body is None:
            return []
    returns: list[Any] = []

    def walk(node: Any) -> None:
        if node is not body and node.type in {
            "function_declaration",
            "function_expression",
            "arrow_function",
            "method_definition",
        }:
            return
        if node.type == "return_statement":
            expr = next(
                (c for c in node.children if c.type not in {"return", ";", "comment"}),
                None,
            )
            if expr is not None:
                returns.append(expr)
            return
        for child in node.children:
            walk(child)

    walk(body)
    return returns


def _find_function_node(parsed: JsParseResult, name: str) -> Any | None:
    if not parsed.ok or parsed.root is None:
        return None
    source_bytes = parsed.source_bytes
    found: Any | None = None

    def walk(node: Any) -> None:
        nonlocal found
        if found is not None:
            return
        if node.type == "function_declaration":
            ident = node.child_by_field_name("name")
            if ident is not None and node_text(source_bytes, ident) == name:
                found = node
                return
        for child in node.children:
            walk(child)

    walk(parsed.root)
    if found is not None:
        return found
    init = find_local_initializer(parsed, name)
    if init is not None and init.type in {"arrow_function", "function_expression"}:
        return init
    return None


def resolve_nav_targets(
    source_bytes: bytes,
    expr: Any,
    parsed: JsParseResult,
    project_dir: Path | None,
    source_file: str,
    *,
    aliases: list[tuple[str, list[str]]] | None = None,
    depth: int = 0,
) -> list[str]:
    """Resolve an Angular navigation target expression/array to path candidates."""
    if expr is None or depth > 8:
        return []
    if expr.type == "string":
        value = string_literal_value(source_bytes, expr)
        return [value] if value is not None else []
    if expr.type == "template_string":
        raw = node_text(source_bytes, expr)
        if len(raw) >= 2 and raw[0] == "`" and raw[-1] == "`":
            raw = raw[1:-1]
        return [raw]
    if expr.type == "parenthesized_expression":
        inner = next((c for c in expr.children if c.type not in {"(", ")"}), None)
        return (
            resolve_nav_targets(
                source_bytes, inner, parsed, project_dir, source_file,
                aliases=aliases, depth=depth + 1,
            )
            if inner is not None
            else []
        )
    if expr.type == "array":
        segments: list[str] = []
        for part in expr.children:
            if part.type in {"[", "]", ","}:
                continue
            if part.type == "string":
                val = string_literal_value(source_bytes, part)
                segments.append(val if val is not None else "${dynamic}")
            elif part.type == "template_string":
                raw = node_text(source_bytes, part)
                if len(raw) >= 2 and raw[0] == "`" and raw[-1] == "`":
                    raw = raw[1:-1]
                segments.append(raw)
            elif part.type == "number":
                segments.append(node_text(source_bytes, part))
            elif part.type in _IDENTIFIER_TYPES:
                name = node_text(source_bytes, part)
                local = find_local_initializer(parsed, name)
                if local is not None and local.type in {"string", "template_string"}:
                    val = _static_string(
                        source_bytes, local, parsed, project_dir, source_file, aliases
                    )
                    segments.append(val if val is not None else "${dynamic}")
                else:
                    segments.append("${dynamic}")
            elif part.type == "array":
                nested = resolve_nav_targets(
                    source_bytes, part, parsed, project_dir, source_file,
                    aliases=aliases, depth=depth + 1,
                )
                if nested:
                    segments.extend(nested[0].strip("/").split("/"))
            else:
                segments.append("${dynamic}")
        if not segments:
            return []
        joined = segments[0]
        for segment in segments[1:]:
            if not segment:
                continue
            joined = joined.rstrip("/") + "/" + segment.lstrip("/")
        return [joined if joined.startswith("/") else "/" + joined]
    if expr.type in {"ternary_expression", "conditional_expression"}:
        children = list(expr.children)
        q_index = next((i for i, c in enumerate(children) if c.type == "?"), None)
        c_index = next((i for i, c in enumerate(children) if c.type == ":"), None)
        branches: list[Any] = []
        if q_index is not None and c_index is not None and c_index > q_index:
            branches = [children[q_index + 1], children[c_index + 1]]
        elif q_index is not None and q_index + 1 < len(children):
            branches = [children[q_index + 1]]
        values: list[str] = []
        for branch in branches:
            values.extend(
                resolve_nav_targets(
                    source_bytes, branch, parsed, project_dir, source_file,
                    aliases=aliases, depth=depth + 1,
                )
            )
        return list(dict.fromkeys(values))
    if expr.type == "object":
        props = _object_props(source_bytes, expr)
        if "path" in props:
            return resolve_nav_targets(
                source_bytes, props["path"], parsed, project_dir, source_file,
                aliases=aliases, depth=depth + 1,
            )
        return []
    if expr.type in _IDENTIFIER_TYPES:
        name = node_text(source_bytes, expr)
        local = find_local_initializer(parsed, name)
        if local is not None and local is not expr:
            got = resolve_nav_targets(
                source_bytes, local, parsed, project_dir, source_file,
                aliases=aliases, depth=depth + 1,
            )
            if got:
                return got
        if project_dir is None:
            return []
        binding = extract_import_bindings(parsed).get(name)
        imports = extract_imports(parsed)
        if binding is not None and binding.kind == "namespace":
            return []
        imported_name = (
            binding.imported
            if binding is not None and binding.kind == "named"
            else (None if binding is not None and binding.kind == "default" else name)
        )
        miss = follow_export(
            project_dir,
            Path(source_file),
            name,
            imports,
            resolve_file=lambda pdir, importer, mod: resolve_module_path(
                pdir, importer, mod, aliases=aliases
            ),
            imported_name=imported_name,
        )
        if miss.ok and miss.binding_node is not None and miss.parsed is not None:
            target_rel = (
                _rel_posix(miss.module_path, project_dir)
                if miss.module_path is not None
                else source_file
            )
            return resolve_nav_targets(
                miss.parsed.source_bytes,
                miss.binding_node,
                miss.parsed,
                project_dir,
                target_rel,
                aliases=aliases,
                depth=depth + 1,
            )
        return []
    if expr.type == "call_expression":
        callee = expr.children[0] if expr.children else None
        if callee is None or callee.type != "identifier":
            return []
        func_name = node_text(source_bytes, callee)
        func = _find_function_node(parsed, func_name)
        target_parsed = parsed
        target_source_bytes = source_bytes
        target_source_file = source_file
        if func is None and project_dir is not None:
            binding = extract_import_bindings(parsed).get(func_name)
            if binding is not None and binding.kind != "namespace":
                target = resolve_module_path(
                    project_dir, Path(source_file), binding.module, aliases=aliases
                )
                if target is not None:
                    target_parsed = parse_js_ts(project_dir / target)
                    if target_parsed.ok:
                        imported = binding.imported if binding.kind == "named" else func_name
                        func = _find_function_node(target_parsed, imported)
                        if func is not None:
                            target_source_bytes = target_parsed.source_bytes
                            target_source_file = target
        if func is None:
            return []
        values: list[str] = []
        for return_expr in _function_return_nodes(target_source_bytes, func):
            values.extend(
                resolve_nav_targets(
                    target_source_bytes,
                    return_expr,
                    target_parsed,
                    project_dir,
                    target_source_file,
                    aliases=aliases,
                    depth=depth + 1,
                )
            )
        return list(dict.fromkeys(values))
    return []


# ---------------------------------------------------------------------------
# Template & TS navigation extraction
# ---------------------------------------------------------------------------


def _parse_template_tag_attrs(attr_text: str) -> list[tuple[str, str | None, bool]]:
    attrs: list[tuple[str, str | None, bool]] = []
    for match in _ATTR_RE.finditer(attr_text):
        name = match.group("name")
        if not name:
            continue
        value = match.group("value")
        bound = False
        clean = name
        if clean.startswith("[") and clean.endswith("]"):
            bound = True
            clean = clean[1:-1]
        elif clean.lower().startswith("bind-"):
            bound = True
            clean = clean[5:]
        attrs.append((clean, value, bound))
    return attrs


def _parse_expression_node(expr: str) -> tuple[JsParseResult, Any] | None:
    script = f"const __ng_target = {expr};"
    parsed = parse_js_ts(Path("__ng_expr__.ts"), source=script)
    if not parsed.ok or parsed.root is None:
        return None
    node = find_local_initializer(parsed, "__ng_target")
    if node is None:
        return None
    return parsed, node


def extract_template_navigation(
    template_text: str,
    template_offset: int,
    full_text: str,
    source_file: str,
    from_path: str | None,
    *,
    project_dir: Path | None = None,
    aliases: list[tuple[str, list[str]]] | None = None,
) -> tuple[list[NavEdge], list[JourneyGap]]:
    edges: list[NavEdge] = []
    gaps: list[JourneyGap] = []
    masked = re.sub(
        r"<!--.*?-->",
        lambda m: re.sub(r"[^\n]", " ", m.group(0)),
        template_text,
        flags=re.S,
    )

    def emit(raw: str | None, kind: str, line: int, msg: str | None = None, *, gap: bool = True) -> None:
        if raw is None:
            if gap and msg:
                gaps.append(
                    JourneyGap(
                        message=msg,
                        source_file=source_file,
                        source_line=line,
                        confidence=Confidence.LOW,
                    )
                )
            return
        value = raw.strip()
        if not value or _looks_external(value):
            return
        if value.startswith("#/"):
            value = value[1:]
        elif value.startswith("#"):
            return
        value = value.split("?", 1)[0].split("#", 1)[0]
        if not value:
            return
        if value.lower().endswith(_ASSET_SUFFIXES):
            return
        if value.startswith(("./", "../")) and from_path:
            # Resolve relative template links against the owning route.
            base_parts = [] if from_path == "/" else from_path.strip("/").split("/")[:-1]
            for part in value.split("/"):
                if part in {"", "."}:
                    continue
                if part == "..":
                    if base_parts:
                        base_parts.pop()
                    continue
                base_parts.append(part)
            value = "/" + "/".join(base_parts) if base_parts else "/"
        normalized = normalize_url_path(value) if "${" not in value else value
        edges.append(
            NavEdge(
                from_path=from_path,
                to_path=normalized,
                source_file=source_file,
                source_line=line,
                kind=kind,
                confidence=Confidence.HIGH,
            )
        )

    for match in _TAG_RE.finditer(masked):
        tag = match.group("tag")
        if tag.lower() in {"script", "style"}:
            continue
        attrs = _parse_template_tag_attrs(match.group("attrs") or "")
        attr_map = {name.lower(): (value, bound) for name, value, bound in attrs}
        line = full_text[: template_offset + match.start()].count("\n") + 1

        link_attr = attr_map.get("routerlink")
        if link_attr is not None:
            value, bound = link_attr
            if value is not None:
                if not bound:
                    emit(value, "link", line)
                else:
                    parsed_expr = _parse_expression_node(value)
                    targets: list[str] = []
                    if parsed_expr is not None:
                        parsed, node = parsed_expr
                        targets = resolve_nav_targets(
                            parsed.source_bytes,
                            node,
                            parsed,
                            project_dir,
                            source_file,
                            aliases=aliases,
                        )
                    if targets:
                        for target in targets:
                            emit(target, "link", line, gap=False)
                    else:
                        gaps.append(
                            JourneyGap(
                                message=f"dynamic routerLink target unresolved: {value}",
                                source_file=source_file,
                                source_line=line,
                                confidence=Confidence.LOW,
                            )
                        )

        href_attr = attr_map.get("href")
        if href_attr is not None:
            value, bound = href_attr
            if value is not None:
                if not bound:
                    emit(value, "anchor", line)
                else:
                    parsed_expr = _parse_expression_node(value)
                    if parsed_expr is not None:
                        parsed, node = parsed_expr
                        for target in resolve_nav_targets(
                            parsed.source_bytes,
                            node,
                            parsed,
                            project_dir,
                            source_file,
                            aliases=aliases,
                        ):
                            emit(target, "anchor", line, gap=False)

    return edges, gaps


def extract_nav_from_parse(
    parsed: JsParseResult,
    source_file: str,
    from_path: str | None,
    *,
    project_dir: Path | None = None,
    aliases: list[tuple[str, list[str]]] | None = None,
    line_offset: int = 0,
) -> tuple[list[NavEdge], list[JourneyGap]]:
    """Extract router.navigate / navigateByUrl / nav config from TS/JS."""
    if not parsed.ok or parsed.root is None:
        return [], []
    source_bytes = parsed.source_bytes
    edges: list[NavEdge] = []
    gaps: list[JourneyGap] = []

    def emit_targets(raw_targets: list[str], line: int, msg: str) -> None:
        if not raw_targets:
            gaps.append(
                JourneyGap(
                    message=msg,
                    source_file=source_file,
                    source_line=line + line_offset,
                    confidence=Confidence.LOW,
                )
            )
            return
        for raw in raw_targets:
            value = raw.strip()
            if not value or _looks_external(value):
                continue
            if value.startswith("#/"):
                value = value[1:]
            elif value.startswith("#"):
                continue
            value = value.split("?", 1)[0].split("#", 1)[0]
            if not value:
                continue
            if value.lower().endswith(_ASSET_SUFFIXES):
                continue
            normalized = normalize_url_path(value) if "${" not in value else value
            edges.append(
                NavEdge(
                    from_path=from_path,
                    to_path=normalized,
                    source_file=source_file,
                    source_line=line + line_offset,
                    kind="navigate",
                    confidence=Confidence.HIGH,
                )
            )

    def router_method(call: Any) -> tuple[str, Any] | None:
        if not call.children:
            return None
        callee = call.children[0]
        if callee.type != "member_expression":
            return None
        parts = [c for c in callee.children if c.type in {"identifier", "property_identifier"}]
        if not parts:
            return None
        method = node_text(source_bytes, parts[-1])
        if method not in ROUTER_METHODS:
            return None
        # Receiver may itself be a member expression (``this.router.navigate``).
        return method, call

    def nav_config_target(obj: Any) -> tuple[str, int] | None:
        props = _object_props(source_bytes, obj)
        keys = set(props)
        if not (keys & {"label", "name"}):
            return None
        for key in ("routerLink", "path", "href"):
            node = props.get(key)
            if node is None or node.type not in {"string", "template_string"}:
                continue
            raw = (
                string_literal_value(source_bytes, node)
                if node.type == "string"
                else node_text(source_bytes, node)
            )
            if raw is None:
                continue
            if node.type == "template_string" and raw.startswith("`") and raw.endswith("`"):
                raw = raw[1:-1]
            if not raw.startswith(("/", "#/")) or _looks_external(raw):
                continue
            return raw, node.start_point[0] + 1
        return None

    def walk(node: Any, in_array: bool = False) -> None:
        if node.type == "call_expression":
            found = router_method(node)
            if found is not None:
                method, call = found
                line = call.start_point[0] + 1
                args = _call_args(call)
                if not args:
                    gaps.append(
                        JourneyGap(
                            message=f"dynamic router.{method} target unresolved",
                            source_file=source_file,
                            source_line=line + line_offset,
                            confidence=Confidence.LOW,
                        )
                    )
                else:
                    targets = resolve_nav_targets(
                        source_bytes,
                        args[0],
                        parsed,
                        project_dir,
                        source_file,
                        aliases=aliases,
                    )
                    emit_targets(
                        targets,
                        line,
                        f"dynamic router.{method} target unresolved",
                    )

        if node.type == "object" and in_array:
            target = nav_config_target(node)
            if target is not None:
                raw, line = target
                value = raw.split("?", 1)[0].split("#", 1)[0]
                if value:
                    edges.append(
                        NavEdge(
                            from_path=from_path,
                            to_path=(
                                normalize_url_path(value)
                                if "${" not in value
                                else value
                            ),
                            source_file=source_file,
                            source_line=line + line_offset,
                            kind="nav_config",
                            confidence=Confidence.HIGH,
                        )
                    )

        if node.type == "array":
            for child in node.children:
                walk(child, True)
            return
        if node.type == "object":
            for child in node.children:
                walk(child, in_array)
            return
        if in_array and node.type in {"pair", "spread_element"}:
            for child in node.children:
                walk(child, True)
            return
        for child in node.children:
            walk(child, False)

    walk(parsed.root)
    return edges, gaps


def _build_template_owner_map(project_dir: Path) -> dict[str, str]:
    """Map external template files (project-relative) → owner component file."""
    owners: dict[str, str] = {}
    for path in iter_files(project_dir):
        if path.suffix not in SOURCE_EXTENSIONS:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        for match in _TEMPLATE_URL_RE.finditer(text):
            template_url = match.group(1)
            resolved = (
                (path.parent / template_url).resolve()
                if template_url.startswith(".")
                else (project_dir / template_url).resolve()
            )
            if resolved.is_file():
                owners[_rel_posix(resolved, project_dir)] = _rel_posix(path, project_dir)
    return owners


def extract_navigation(
    project_dir: Path,
    routes: list[RouteNode] | tuple[RouteNode, ...],
    *,
    route_data: AngularRouteData | None = None,
) -> tuple[list[NavEdge], list[JourneyGap]]:
    project_dir = project_dir.resolve()
    file_routes = build_file_route_index(routes)
    known_routes = {route.url_path for route in routes}
    _base, aliases = load_path_aliases(project_dir)
    if route_data is None:
        route_data = extract_route_data(project_dir)
    template_owners = _build_template_owner_map(project_dir)
    edges: list[NavEdge] = []
    gaps: list[JourneyGap] = []
    seen: set[tuple[str | None, str, str, str]] = set()

    def add_edges(raw_edges: list[NavEdge], raw_gaps: list[JourneyGap]) -> None:
        gaps.extend(raw_gaps)
        for edge in raw_edges:
            to_path = edge.to_path
            confidence = edge.confidence
            if "${" in to_path:
                softened = soften_template_to(to_path, known_routes)
                if softened is None:
                    gaps.append(
                        JourneyGap(
                            message=f"dynamic target unresolved: {to_path}",
                            source_file=edge.source_file,
                            source_line=edge.source_line,
                            confidence=Confidence.LOW,
                        )
                    )
                    continue
                to_path = softened
                confidence = Confidence.MEDIUM
            else:
                to_path = normalize_url_path(to_path)
                if known_routes and to_path not in known_routes:
                    matched = match_route_pattern(to_path, known_routes)
                    if matched is not None:
                        to_path = matched
                        confidence = Confidence.MEDIUM
            new_edge = NavEdge(
                from_path=edge.from_path,
                to_path=to_path,
                source_file=edge.source_file,
                source_line=edge.source_line,
                kind=edge.kind,
                confidence=confidence,
            )
            key = (
                new_edge.from_path,
                new_edge.to_path,
                new_edge.kind,
                new_edge.source_file,
            )
            if key in seen:
                continue
            seen.add(key)
            edges.append(new_edge)
            if (
                known_routes
                and new_edge.to_path not in known_routes
                and new_edge.to_path != "*"
                and new_edge.confidence in {Confidence.HIGH, Confidence.MEDIUM}
            ):
                gaps.append(
                    JourneyGap(
                        message=f"nav target not in route tree: {new_edge.to_path}",
                        source_file=new_edge.source_file,
                        source_line=new_edge.source_line,
                        confidence=Confidence.MEDIUM,
                    )
                )

    for path in iter_files(project_dir):
        suffix = path.suffix.lower()
        if suffix not in set(SOURCE_EXTENSIONS) | {".html"}:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        source_file = _rel_posix(path, project_dir)

        if suffix == ".html":
            if not any(marker in text for marker in TEMPLATE_NAV_MARKERS):
                continue
            owner = template_owners.get(source_file)
            from_path = from_path_for_file(owner, file_routes) if owner else None
            if from_path is None:
                from_path = from_path_for_file(source_file, file_routes)
            t_edges, t_gaps = extract_template_navigation(
                text,
                0,
                text,
                source_file,
                from_path,
                project_dir=project_dir,
                aliases=aliases,
            )
            add_edges(t_edges, t_gaps)
            continue

        # TS/JS: router.navigate / navigateByUrl / nav config.
        if not any(marker in text for marker in NAV_SCAN_MARKERS):
            continue
        parsed = parse_js_ts(path)
        if not parsed.ok or parsed.root is None:
            gaps.append(
                JourneyGap(
                    message=f"nav parse failed for {source_file}: {parsed.detail}",
                    source_file=source_file,
                    confidence=Confidence.LOW,
                )
            )
            continue
        from_path = from_path_for_file(source_file, file_routes)
        n_edges, n_gaps = extract_nav_from_parse(
            parsed,
            source_file,
            from_path,
            project_dir=project_dir,
            aliases=aliases,
        )
        add_edges(n_edges, n_gaps)

        # Inline @Component template.
        for match in _INLINE_TEMPLATE_RE.finditer(text):
            body = match.group("body")
            if "routerLink" not in body and "href=" not in body:
                continue
            offset = text[: match.start("body")].count("\n")
            t_edges, t_gaps = extract_template_navigation(
                body,
                match.start("body"),
                text,
                source_file,
                from_path,
                project_dir=project_dir,
                aliases=aliases,
            )
            add_edges(t_edges, t_gaps)

    for from_url, target, source_file, line in route_data.redirects:
        add_edges(
            [
                NavEdge(
                    from_path=from_url,
                    to_path=target,
                    source_file=source_file,
                    source_line=line,
                    kind="redirect",
                    confidence=Confidence.HIGH,
                )
            ],
            [],
        )

    return edges, gaps


class AngularExtractor:
    """Angular plugin — TS route tables + HTML template / router navigation."""

    framework = "angular"

    def extract(
        self,
        project_dir: Path,
        detection: FrameworkDetection,
    ) -> JourneyGraph:
        del detection
        project_dir = project_dir.resolve()
        route_data = extract_route_data(project_dir)
        routes = route_data.routes
        gaps = list(route_data.gaps)
        edges, nav_gaps = extract_navigation(project_dir, routes, route_data=route_data)
        gaps.extend(nav_gaps)

        return JourneyGraph(
            framework=self.framework,
            project_root=project_dir,
            routes=tuple(routes),
            edges=tuple(edges),
            gaps=tuple(gaps),
            meta={
                **route_data.meta,
                "parser": "tree_sitter",
                "edges": str(len(edges)),
            },
        )
