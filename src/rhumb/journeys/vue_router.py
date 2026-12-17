"""Vue Router journey plugin — router TS/JS config + .vue SFC navigation.

Route discovery:
- ``createRouter({ routes })`` route arrays from ``router/index.ts`` or any
  JS/TS module importing ``vue-router`` / calling ``createRouter``.
- Nested ``children`` records, named routes, redirects, aliases, dynamic
  ``:param`` segments and catch-all routes (``:pathMatch(.*)*``).
- Components resolved from imported identifiers, async ``() => import(...)``
  and ``defineAsyncComponent(...)`` calls, including tsconfig/jsconfig aliases.

Navigation:
- ``.vue`` SFC templates: ``<router-link to>`` / ``<RouterLink :to>``
  (path or named route object), internal ``<a href>`` and component ``href``.
- ``.vue`` script blocks and JS/TS modules: ``router.push|replace(...)``
  and ``this.$router.push|replace(...)`` with string, template, path object,
  named route object, local/imported constants or conditional branches.
- Dynamic templates soften against the route table; unresolved targets become
  gaps, never guessed edges.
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

SOURCE_EXTENSIONS = (".tsx", ".ts", ".jsx", ".js", ".mjs", ".cjs")
MODULE_EXTENSIONS = (".vue", ".tsx", ".ts", ".jsx", ".js", ".mjs", ".cjs")
NAV_SCAN_MARKERS = (
    "vue-router",
    "router.push",
    "router.replace",
    "$router",
    "useRouter(",
    "<RouterLink",
    "<router-link",
    "<RouterLink",
    ":to=",
    "to=",
    "href=",
)
ROUTER_METHODS = {"push", "replace"}
_TEMPLATE_INTERP_RE = re.compile(r"\$\{[^}]+\}")
_TAG_RE = re.compile(r"<(?P<tag>[A-Za-z][\w:.-]*)(?P<attrs>(?:\"[^\"]*\"|'[^']*'|[^>\"'])*?)/?>")
_ATTR_RE = re.compile(
    r"""(?P<name>[:@A-Za-z_][\w:.-]*)(?:\s*=\s*(?P<quote>["'])(?P<value>.*?)(?P=quote))?""",
    re.S,
)
_SCRIPT_RE = re.compile(r"<script\b(?P<attrs>[^>]*)>(?P<body>.*?)</script>", re.S | re.I)
_STYLE_RE = re.compile(r"<style\b[^>]*>.*?</style>", re.S | re.I)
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


@dataclass
class VueRouteData:
    routes: list[RouteNode] = field(default_factory=list)
    gaps: list[JourneyGap] = field(default_factory=list)
    names: dict[str, str] = field(default_factory=dict)
    # (from_url, target_kind, target_value, source_file, source_line)
    redirects: list[tuple[str, str, str, str, int]] = field(default_factory=list)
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
    """Load tsconfig/jsconfig path aliases plus the common Vue ``@`` fallback."""
    project_dir = project_dir.resolve()
    for name in ("tsconfig.json", "jsconfig.json", "tsconfig.app.json"):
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

    # Vite/Vue CLI commonly maps ``@/`` to project root or ``src/`` without
    # always declaring it in tsconfig paths.
    fallback_root = project_dir / "src" if (project_dir / "src").is_dir() else project_dir
    return project_dir, [("@/*", [str(fallback_root.relative_to(project_dir) / "*")])]


def _candidate_files(base: Path) -> list[Path]:
    if base.suffix and base.is_file():
        return [base]
    candidates: list[Path] = []
    if base.suffix:
        candidates.append(base)
    else:
        candidates.extend(base.with_suffix(ext) for ext in MODULE_EXTENSIONS)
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
    """Resolve relative or aliased module specifier to an existing file."""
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
    """Join Vue nested route paths; absolute child paths reset to root."""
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
    if path.strip() in {"*", "/*"}:
        return True
    if re.search(r"/:[A-Za-z_]\w*\(\.\*\)[*+]?", path):
        return True
    return "(.*)" in path and path.rstrip().endswith(("*", "+"))


def _looks_external(value: str) -> bool:
    lowered = value.lower()
    return lowered.startswith(
        (
            "http://",
            "https://",
            "mailto:",
            "tel:",
            "javascript:",
            "data:",
            "//",
        )
    )


def _route_confidence(path: str, wildcard: bool) -> Confidence:
    if wildcard or ":" in path:
        return Confidence.MEDIUM
    return Confidence.HIGH


def _is_dynamic_segment(part: str) -> bool:
    return part.startswith(":") or part == "*" or "(" in part and ")" in part


def _is_wildcard_segment(part: str) -> bool:
    if part in {"*", "(.*)", "(.*)*"}:
        return True
    if "pathMatch" in part or "(.*)" in part:
        return True
    return False


def _route_regex(route: str) -> re.Pattern[str]:
    parts = [part for part in route.strip("/").split("/") if part]
    body: list[str] = []
    for part in parts:
        if _is_wildcard_segment(part):
            body.append(r"(?:/.*)?")
        elif _is_dynamic_segment(part):
            body.append(r"/[^/]+")
        else:
            body.append("/" + re.escape(part))
    return re.compile("^" + "".join(body) + "/?$")


def match_route_pattern(target: str, known_routes: set[str]) -> str | None:
    """Map a concrete literal onto a Vue ``:param`` / catch-all route."""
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
            if _is_wildcard_segment(route_part):
                if ri != len(route_parts) - 1:
                    matched = False
                    break
                i = len(target_parts)
                break
            if i >= len(target_parts):
                matched = False
                break
            target_part = target_parts[i]
            if _is_dynamic_segment(route_part):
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
            -sum(1 for part in item.split("/") if part and not _is_dynamic_segment(part)),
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
            name = node_text(source_bytes, child)
            # Keep the identifier-like node so callers can resolve it normally.
            props[name] = child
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


_IDENTIFIER_TYPES = {
    "identifier",
    "shorthand_property_identifier",
    "shorthand_property_identifier_pattern",
}


def _identifier_name(source_bytes: bytes, node: Any) -> str | None:
    if node is not None and node.type in _IDENTIFIER_TYPES:
        return node_text(source_bytes, node)
    return None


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
        if "${" not in raw:
            return raw
        return None
    if node.type == "parenthesized_expression":
        inner = next((c for c in node.children if c.type not in {"(", ")"}), None)
        return _static_string(
            source_bytes, inner, parsed, project_dir, source_file, aliases, depth=depth + 1
        )
    if node.type in _IDENTIFIER_TYPES:
        name = _identifier_name(source_bytes, node)
        if name is None:
            return None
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


def _find_route_candidates(project_dir: Path) -> list[Path]:
    project_dir = project_dir.resolve()
    candidates: list[Path] = []
    for path in iter_files(project_dir):
        if path.suffix not in SOURCE_EXTENSIONS:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        has_router = "createRouter" in text or "createWebHistory" in text or "createWebHashHistory" in text or "createMemoryHistory" in text
        has_vue_router_import = "vue-router" in text
        has_route_array = "routes" in text and "path" in text and ("component" in text or "children" in text or "redirect" in text)
        if has_router or (has_vue_router_import and has_route_array):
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
        name = _identifier_name(source_bytes, node)
        if name is None:
            return None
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
    if node.type == "object":
        props = _object_props(source_bytes, node)
        if "default" in props:
            return _resolve_component(
                source_bytes, props["default"], parsed, project_dir, file_rel, imports, aliases
            )
        for value in props.values():
            resolved = _resolve_component(
                source_bytes, value, parsed, project_dir, file_rel, imports, aliases
            )
            if resolved:
                return resolved
    return None


def _extract_redirect(
    source_bytes: bytes,
    node: Any | None,
    parsed: JsParseResult,
    project_dir: Path | None,
    source_file: str,
    aliases: list[tuple[str, list[str]]] | None,
) -> tuple[str, str] | None:
    """Return ``(kind, value)`` where kind is ``path`` or ``name``."""
    if node is None:
        return None
    if node.type == "object":
        props = _object_props(source_bytes, node)
        if "path" in props:
            value = _static_string(
                source_bytes, props["path"], parsed, project_dir, source_file, aliases
            )
            if value is not None:
                return ("path", value)
        if "name" in props:
            value = _static_string(
                source_bytes, props["name"], parsed, project_dir, source_file, aliases
            )
            if value is not None:
                return ("name", value)
        return None
    value = _static_string(source_bytes, node, parsed, project_dir, source_file, aliases)
    if value is not None:
        return ("path", value)
    return None


def extract_route_data(project_dir: Path) -> VueRouteData:
    """Full Vue Router route-table extraction plus names/redirects metadata."""
    project_dir = project_dir.resolve()
    data = VueRouteData(
        meta={
            "route_source": "config_ast",
            "dynamic_form": "vue",
        }
    )
    base, aliases = load_path_aliases(project_dir)
    candidates = _find_route_candidates(project_dir)
    data.meta["candidates"] = str(len(candidates))
    seen_urls: dict[str, str] = {}
    visited_modules: set[str] = set()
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
        name: str | None = None,
        alias: bool = False,
    ) -> None:
        url = normalize_url_path(url)
        if url in seen_urls:
            if not alias:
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
        if name and not alias:
            data.names.setdefault(name, url)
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
        """Resolve identifiers/spreads that reference a route array module."""
        if node.type == "array":
            return node, parsed, file_rel, imports
        if node.type in _IDENTIFIER_TYPES:
            name = _identifier_name(source_bytes, node)
            if name is None:
                return None, parsed, file_rel, imports
            local = find_local_initializer(parsed, name)
            if local is None:
                local = find_exported_initializer(parsed, name)
            if local is not None:
                if local.type in {"array", "object"}:
                    return local, parsed, file_rel, imports
                if local.type == "identifier":
                    inner_name = node_text(source_bytes, local)
                    return resolve_array_value(
                        local,
                        parsed=parsed,
                        source_bytes=source_bytes,
                        file_rel=file_rel,
                        imports=imports,
                    ) if inner_name else (None, parsed, file_rel, imports)
            if project_dir is not None:
                bindings = extract_import_bindings(parsed)
                binding = bindings.get(name)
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
                module_key = target_rel
                if module_key in visited_modules and target_rel != file_rel:
                    continue
                visited_modules.add(module_key)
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
                    raw = node_text(source_bytes, path_node).strip("`")
                    path = raw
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
            props.get("component") or props.get("components"),
            parsed,
            project_dir,
            file_rel,
            imports,
            aliases,
        )
        name = _static_string(
            source_bytes, props.get("name"), parsed, project_dir, file_rel, aliases
        )
        redirect_target = _extract_redirect(
            source_bytes,
            props.get("redirect"),
            parsed,
            project_dir,
            file_rel,
            aliases,
        )
        children_node = props.get("children")
        has_children = children_node is not None and children_node.type == "array"
        is_leaf = not has_children

        full = join_route_paths(parent_prefix or "/", path) if path is not None else parent_prefix or "/"
        wildcard = _is_wildcard_path(full)
        confidence = _route_confidence(full, wildcard)
        if path_dynamic:
            confidence = Confidence.LOW
        is_index = is_leaf and (path == "" or path == "/" or full == "/")

        if has_children:
            child_layout = component or layout
            child_prefix = full if path not in {None, ""} else (parent_prefix or "/")
            # A child with path "" owns the parent's URL (default/index child);
            # do not emit the layout parent as a competing route for that URL.
            has_default_child = False
            for child in children_node.children:
                if child.type != "object":
                    continue
                child_props = _object_props(source_bytes, child)
                child_path = child_props.get("path")
                if child_path is not None and child_path.type == "string":
                    if string_literal_value(source_bytes, child_path) == "":
                        has_default_child = True
                        break
            if path not in {None, ""} and not has_default_child:
                emit_route(
                    full,
                    component=component,
                    source_file=file_rel,
                    source_line=line,
                    is_index=is_index,
                    is_wildcard=wildcard,
                    layout=layout,
                    confidence=confidence,
                    name=name,
                )
            if redirect_target is not None and path is not None:
                data.redirects.append(
                    (normalize_url_path(full), redirect_target[0], redirect_target[1], file_rel, line)
                )
            walk_route_array(
                children_node,
                parent_prefix=child_prefix,
                layout=child_layout,
                parsed=parsed,
                source_bytes=source_bytes,
                file_rel=file_rel,
                imports=imports,
            )
            return

        if path is None and component is None and redirect_target is None and not name:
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
            name=name,
        )
        if redirect_target is not None and path is not None:
            data.redirects.append(
                (normalize_url_path(full), redirect_target[0], redirect_target[1], file_rel, line)
            )

        # Vue Router aliases are additional reachable URLs for the same record.
        alias_node = props.get("alias")
        alias_nodes: list[Any] = []
        if alias_node is not None:
            if alias_node.type == "array":
                alias_nodes = [c for c in alias_node.children if c.type not in {"[", "]", ","}]
            else:
                alias_nodes = [alias_node]
        for alias_item in alias_nodes:
            alias_value = _static_string(
                source_bytes, alias_item, parsed, project_dir, file_rel, aliases
            )
            if not alias_value:
                continue
            alias_full = (
                join_route_paths(parent_prefix or "/", alias_value)
                if not alias_value.startswith("/")
                else normalize_url_path(alias_value)
            )
            emit_route(
                alias_full,
                component=component,
                source_file=file_rel,
                source_line=line,
                is_index=alias_full == "/",
                is_wildcard=_is_wildcard_path(alias_full),
                layout=layout,
                confidence=_route_confidence(alias_full, _is_wildcard_path(alias_full)),
                alias=True,
            )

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
        found_create = False

        def walk_ast(node: Any) -> None:
            nonlocal found_create
            if node.type == "call_expression" and node.children:
                callee = node.children[0]
                if callee.type == "identifier" and node_text(source_bytes, callee) == "createRouter":
                    found_create = True
                    arg = _first_call_arg(node)
                    if arg is None or arg.type != "object":
                        data.gaps.append(
                            JourneyGap(
                                message="createRouter config is not a static object",
                                source_file=file_rel,
                                source_line=node.start_point[0] + 1,
                                confidence=Confidence.MEDIUM,
                            )
                        )
                        return
                    config_props = _object_props(source_bytes, arg)
                    routes_node = config_props.get("routes")
                    if routes_node is None:
                        data.gaps.append(
                            JourneyGap(
                                message="createRouter config has no routes property",
                                source_file=file_rel,
                                source_line=node.start_point[0] + 1,
                                confidence=Confidence.MEDIUM,
                            )
                        )
                        return
                    target, target_parsed, target_rel, target_imports = resolve_array_value(
                        routes_node,
                        parsed=parsed,
                        source_bytes=source_bytes,
                        file_rel=file_rel,
                        imports=imports,
                    )
                    if target is None:
                        data.gaps.append(
                            JourneyGap(
                                message="createRouter routes value is not a static array",
                                source_file=file_rel,
                                source_line=node.start_point[0] + 1,
                                confidence=Confidence.MEDIUM,
                            )
                        )
                        return
                    if target.type == "array":
                        walk_route_array(
                            target,
                            parent_prefix="/",
                            layout=None,
                            parsed=target_parsed,
                            source_bytes=target_parsed.source_bytes,
                            file_rel=target_rel,
                            imports=target_imports,
                        )
                    elif target.type == "object":
                        walk_route_object(
                            target,
                            parent_prefix="/",
                            layout=None,
                            parsed=target_parsed,
                            source_bytes=target_parsed.source_bytes,
                            file_rel=target_rel,
                            imports=target_imports,
                        )
            for child in node.children:
                walk_ast(child)

        walk_ast(parsed.root)
        if not found_create:
            # A candidate route module may export the array directly.
            for export_name in ("routes", "default"):
                node = (
                    find_exported_initializer(parsed, None, default=True)
                    if export_name == "default"
                    else find_exported_initializer(parsed, export_name)
                )
                if node is not None and node.type in {"array", "object"}:
                    if node.type == "array":
                        walk_route_array(
                            node,
                            parent_prefix="/",
                            layout=None,
                            parsed=parsed,
                            source_bytes=source_bytes,
                            file_rel=file_rel,
                            imports=imports,
                        )
                    else:
                        walk_route_object(
                            node,
                            parent_prefix="/",
                            layout=None,
                            parsed=parsed,
                            source_bytes=source_bytes,
                            file_rel=file_rel,
                            imports=imports,
                        )
                    break

    if not candidates:
        data.gaps.append(
            JourneyGap(
                message="no vue-router route config found",
                confidence=Confidence.LOW,
            )
        )
    elif not data.routes:
        data.gaps.append(
            JourneyGap(
                message="no static vue-router routes found",
                confidence=Confidence.LOW,
            )
        )
    return data


def extract_routes(project_dir: Path) -> tuple[list[RouteNode], list[JourneyGap], dict[str, str]]:
    """Public route-table helper: routes + gaps + meta."""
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


def _resolve_name_target(
    name: str,
    route_names: dict[str, str] | None,
) -> str | None:
    if not route_names:
        return None
    return route_names.get(name)


def resolve_nav_targets(
    source_bytes: bytes,
    expr: Any,
    parsed: JsParseResult,
    project_dir: Path | None,
    source_file: str,
    *,
    aliases: list[tuple[str, list[str]]] | None = None,
    route_names: dict[str, str] | None = None,
    depth: int = 0,
) -> list[str]:
    """Resolve a Vue navigation target expression to static path candidates."""
    if expr is None or depth > 8:
        return []

    out: list[str] = []

    def add(values: list[str]) -> list[str]:
        return list(dict.fromkeys(list(out) + list(values)))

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
                aliases=aliases, route_names=route_names, depth=depth + 1,
            )
            if inner is not None
            else []
        )

    if expr.type == "object":
        props = _object_props(source_bytes, expr)
        if "path" in props:
            value_node = props["path"]
            if value_node.type in {"string", "template_string"}:
                raw = (
                    string_literal_value(source_bytes, value_node)
                    if value_node.type == "string"
                    else node_text(source_bytes, value_node)
                )
                if raw is not None:
                    if value_node.type == "template_string" and raw.startswith("`") and raw.endswith("`"):
                        raw = raw[1:-1]
                    return [raw]
            return resolve_nav_targets(
                source_bytes, value_node, parsed, project_dir, source_file,
                aliases=aliases, route_names=route_names, depth=depth + 1,
            )
        if "name" in props:
            name_node = props["name"]
            if name_node.type in {"string", "template_string"}:
                raw = (
                    string_literal_value(source_bytes, name_node)
                    if name_node.type == "string"
                    else node_text(source_bytes, name_node).strip("`")
                )
                if raw is not None:
                    target = _resolve_name_target(raw, route_names)
                    return [target] if target is not None else []
            value = _static_string(
                source_bytes, name_node, parsed, project_dir, source_file, aliases
            )
            if value is not None:
                target = _resolve_name_target(value, route_names)
                return [target] if target is not None else []
        return []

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
                    aliases=aliases, route_names=route_names, depth=depth + 1,
                )
            )
        return list(dict.fromkeys(values))

    if expr.type in _IDENTIFIER_TYPES:
        name = _identifier_name(source_bytes, expr)
        if name is None:
            return []
        local = find_local_initializer(parsed, name)
        if local is not None and local is not expr:
            got = resolve_nav_targets(
                source_bytes, local, parsed, project_dir, source_file,
                aliases=aliases, route_names=route_names, depth=depth + 1,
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
                route_names=route_names,
                depth=depth + 1,
            )
        return []

    if expr.type == "member_expression":
        parts = [
            c for c in expr.children if c.type in {"identifier", "property_identifier"}
        ]
        if len(parts) < 2:
            return []
        obj_name = node_text(source_bytes, parts[0])
        prop_name = node_text(source_bytes, parts[-1])
        local_obj = find_local_initializer(parsed, obj_name)
        if local_obj is not None and local_obj.type == "object":
            value_node = _object_props(source_bytes, local_obj).get(prop_name)
            if value_node is not None:
                return resolve_nav_targets(
                    source_bytes, value_node, parsed, project_dir, source_file,
                    aliases=aliases, route_names=route_names, depth=depth + 1,
                )
        if project_dir is None:
            return []
        binding = extract_import_bindings(parsed).get(obj_name)
        imports = extract_imports(parsed)
        if binding is not None and binding.kind == "namespace":
            return []
        imported_name = (
            binding.imported if binding is not None and binding.kind == "named" else obj_name
        )
        miss = follow_export(
            project_dir,
            Path(source_file),
            obj_name,
            imports,
            resolve_file=lambda pdir, importer, mod: resolve_module_path(
                pdir, importer, mod, aliases=aliases
            ),
            imported_name=imported_name,
        )
        if (
            miss.ok
            and miss.binding_node is not None
            and miss.parsed is not None
            and miss.binding_node.type == "object"
        ):
            value_node = _object_props(
                miss.parsed.source_bytes, miss.binding_node
            ).get(prop_name)
            if value_node is not None:
                target_rel = (
                    _rel_posix(miss.module_path, project_dir)
                    if miss.module_path is not None
                    else source_file
                )
                return resolve_nav_targets(
                    miss.parsed.source_bytes,
                    value_node,
                    miss.parsed,
                    project_dir,
                    target_rel,
                    aliases=aliases,
                    route_names=route_names,
                    depth=depth + 1,
                )
        return []

    if expr.type == "call_expression":
        callee = expr.children[0] if expr.children else None
        if callee is None or callee.type != "identifier":
            return []
        func_name = node_text(source_bytes, callee)
        local_func = _find_function_node(parsed, func_name)
        if local_func is None and project_dir is not None:
            binding = extract_import_bindings(parsed).get(func_name)
            if binding is not None and binding.kind != "namespace":
                target = resolve_module_path(
                    project_dir, Path(source_file), binding.module, aliases=aliases
                )
                if target is not None:
                    target_parsed = parse_js_ts(project_dir / target)
                    if target_parsed.ok:
                        func_name = (
                            binding.imported if binding.kind == "named" else func_name
                        )
                        local_func = _find_function_node(target_parsed, func_name)
                        if local_func is not None:
                            parsed = target_parsed
                            source_bytes = target_parsed.source_bytes
                            source_file = target
        if local_func is None:
            return []
        values: list[str] = []
        for return_expr in _function_return_nodes(source_bytes, local_func):
            values.extend(
                resolve_nav_targets(
                    source_bytes, return_expr, parsed, project_dir, source_file,
                    aliases=aliases, route_names=route_names, depth=depth + 1,
                )
            )
        return list(dict.fromkeys(values))

    return out


# ---------------------------------------------------------------------------
# SFC / template / script navigation extraction
# ---------------------------------------------------------------------------


def extract_template_block(text: str) -> tuple[str, int] | None:
    """Return top-level ``<template>`` inner text + absolute start offset."""
    match = re.search(r"<template\b[^>]*>", text, re.I)
    if match is None:
        return None
    start = match.end()
    depth = 1
    pos = start
    tag_re = re.compile(r"<(/?)template\b[^>]*>", re.I)
    while True:
        nxt = tag_re.search(text, pos)
        if nxt is None:
            return text[start:], start
        if nxt.group(1):
            depth -= 1
            if depth == 0:
                return text[start : nxt.start()], start
        else:
            if not nxt.group(0).rstrip().endswith("/>"):
                depth += 1
        pos = nxt.end()


def extract_script_blocks(text: str) -> list[tuple[str, str, int]]:
    """Return list of ``(attrs, body, line_offset)`` for each script block."""
    blocks: list[tuple[str, str, int]] = []
    for match in _SCRIPT_RE.finditer(text):
        attrs = match.group("attrs") or ""
        body = match.group("body") or ""
        line_offset = text[: match.start("body")].count("\n")
        blocks.append((attrs, body, line_offset))
    return blocks


def _parse_template_tag_attrs(attr_text: str) -> list[tuple[str, str | None, bool]]:
    """Parse HTML attributes into ``(name, value, bound)`` tuples."""
    attrs: list[tuple[str, str | None, bool]] = []
    for match in _ATTR_RE.finditer(attr_text):
        name = match.group("name")
        if not name:
            continue
        value = match.group("value")
        bound = name.startswith(":") or name.startswith("v-bind:")
        clean_name = name
        if name.startswith(":"):
            clean_name = name[1:]
        elif name.startswith("v-bind:"):
            clean_name = name[len("v-bind:") :]
        attrs.append((clean_name, value, bound))
    return attrs


def _parse_expression_node(expr: str) -> tuple[JsParseResult, Any] | None:
    script = f"const __vue_target = {expr};"
    parsed = parse_js_ts(Path("__vue_expr__.ts"), source=script)
    if not parsed.ok or parsed.root is None:
        return None
    node = find_local_initializer(parsed, "__vue_target")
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
    route_names: dict[str, str] | None = None,
) -> tuple[list[NavEdge], list[JourneyGap]]:
    """Extract router-link / anchor / component-href navigation from SFC template."""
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
        tag_lower = tag.lower()
        if tag_lower in {"script", "style", "template"}:
            continue
        attrs = _parse_template_tag_attrs(match.group("attrs") or "")
        attr_map = {name.lower(): (value, bound) for name, value, bound in attrs}
        line = full_text[: template_offset + match.start()].count("\n") + 1
        is_router_link = tag_lower in {"router-link", "routerlink"}

        if is_router_link:
            to_attr = attr_map.get("to")
            if to_attr is None:
                continue
            value, bound = to_attr
            if value is None:
                continue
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
                        route_names=route_names,
                    )
                if targets:
                    for target in targets:
                        emit(target, "link", line, gap=False)
                else:
                    gaps.append(
                        JourneyGap(
                            message=f"dynamic RouterLink to unresolved: {value}",
                            source_file=source_file,
                            source_line=line,
                            confidence=Confidence.LOW,
                        )
                    )
            continue

        if tag_lower == "a":
            href_attr = attr_map.get("href")
            if href_attr is None:
                continue
            value, bound = href_attr
            if value is None:
                continue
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
                        route_names=route_names,
                    ):
                        emit(target, "anchor", line, gap=False)
            continue

        # Pass-through component prop: <AppLink href="/x" />.
        href_attr = attr_map.get("href")
        if href_attr is not None:
            value, bound = href_attr
            if value is None:
                continue
            if not bound:
                if value.startswith("/"):
                    emit(value, "link", line)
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
                        route_names=route_names,
                    ):
                        if target.startswith("/"):
                            emit(target, "link", line, gap=False)

    return edges, gaps


def _collect_router_vars(parsed: JsParseResult, hook_names: set[str]) -> set[str]:
    router_vars = {"router"}
    if not parsed.ok or parsed.root is None:
        return router_vars
    source_bytes = parsed.source_bytes

    def walk(node: Any) -> None:
        if node.type == "variable_declarator":
            ident = None
            init = None
            for child in node.children:
                if child.type == "identifier" and ident is None:
                    ident = node_text(source_bytes, child)
                elif child.type in {"=", "type_annotation"}:
                    continue
                elif ident is not None and init is None:
                    init = child
            if ident and init is not None and init.type == "call_expression" and init.children:
                callee = init.children[0]
                if callee.type == "identifier" and node_text(source_bytes, callee) in hook_names:
                    router_vars.add(ident)
        for child in node.children:
            walk(child)

    walk(parsed.root)
    return router_vars


def _router_method_call(
    source_bytes: bytes, call: Any, router_vars: set[str]
) -> tuple[str, Any] | None:
    if not call.children:
        return None
    callee = call.children[0]
    if callee.type != "member_expression":
        return None
    parts = [c for c in callee.children if c.type in {"identifier", "property_identifier"}]
    if len(parts) < 2:
        return None
    method = node_text(source_bytes, parts[-1])
    if method not in ROUTER_METHODS:
        return None
    receiver_node = callee.children[0] if callee.children else None
    receiver = node_text(source_bytes, receiver_node).strip() if receiver_node is not None else ""
    if receiver not in router_vars and not receiver.endswith("$router") and receiver != "$router":
        return None
    return method, call


def extract_nav_from_parse(
    parsed: JsParseResult,
    source_file: str,
    from_path: str | None,
    *,
    project_dir: Path | None = None,
    aliases: list[tuple[str, list[str]]] | None = None,
    route_names: dict[str, str] | None = None,
    line_offset: int = 0,
) -> tuple[list[NavEdge], list[JourneyGap]]:
    """Extract ``router.push|replace`` navigation from a JS/TS parse tree."""
    if not parsed.ok or parsed.root is None:
        return [], []

    source_bytes = parsed.source_bytes
    bindings = extract_import_bindings(parsed)
    hook_names = {"useRouter"}
    for local, binding in bindings.items():
        if binding.module == "vue-router" and binding.imported == "useRouter":
            hook_names.add(local)
    router_vars = _collect_router_vars(parsed, hook_names)
    edges: list[NavEdge] = []
    gaps: list[JourneyGap] = []

    def emit_targets(
        raw_targets: list[str], method: str, line: int, unresolved_msg: str
    ) -> None:
        if not raw_targets:
            gaps.append(
                JourneyGap(
                    message=unresolved_msg,
                    source_file=source_file,
                    source_line=line,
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

    def walk(node: Any) -> None:
        if node.type == "call_expression":
            found = _router_method_call(source_bytes, node, router_vars)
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
                        route_names=route_names,
                    )
                    emit_targets(
                        targets,
                        method,
                        line,
                        f"dynamic router.{method} target unresolved",
                    )

        if node.type in {"jsx_self_closing_element", "jsx_opening_element"}:
            name = next(
                (
                    node_text(source_bytes, c)
                    for c in node.children
                    if c.type in {"identifier", "member_expression"}
                ),
                None,
            )
            if name in {"RouterLink", "router-link"}:
                # Handle simple JSX RouterLink to="..." in render functions.
                for child in node.children:
                    if child.type != "jsx_attribute":
                        continue
                    attr_name = None
                    raw_val = None
                    for part in child.children:
                        if part.type == "property_identifier":
                            attr_name = node_text(source_bytes, part)
                        elif part.type == "string":
                            raw_val = string_literal_value(source_bytes, part)
                    if attr_name == "to" and raw_val is not None:
                        emit_targets(
                            [raw_val],
                            "link",
                            node.start_point[0] + 1,
                            "dynamic RouterLink to unresolved",
                        )
                        # Attach edge kind as link rather than navigate.
                        if edges:
                            last = edges[-1]
                            edges[-1] = NavEdge(
                                from_path=last.from_path,
                                to_path=last.to_path,
                                source_file=last.source_file,
                                source_line=last.source_line,
                                kind="link",
                                confidence=last.confidence,
                            )

        for child in node.children:
            walk(child)

    walk(parsed.root)
    return edges, gaps


def _script_suffix(attrs: str) -> str:
    lowered = attrs.lower()
    match = re.search(r"""lang\s*=\s*["']([^"']+)["']""", lowered)
    lang = match.group(1) if match else ""
    if "tsx" in lang:
        return ".tsx"
    if "jsx" in lang:
        return ".jsx"
    if "ts" in lang:
        return ".ts"
    return ".js"


def extract_navigation(
    project_dir: Path,
    routes: list[RouteNode] | tuple[RouteNode, ...],
    *,
    route_data: VueRouteData | None = None,
) -> tuple[list[NavEdge], list[JourneyGap]]:
    """Scan a Vue project for navigation in JS/TS modules and ``.vue`` SFCs."""
    project_dir = project_dir.resolve()
    file_routes = build_file_route_index(routes)
    known_routes = {route.url_path for route in routes}
    base, aliases = load_path_aliases(project_dir)
    del base
    if route_data is None:
        route_data = extract_route_data(project_dir)
    route_names = route_data.names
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
                            message=f"dynamic href target unresolved: {to_path}",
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
        if suffix not in set(SOURCE_EXTENSIONS) | {".vue"}:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if not any(marker in text for marker in NAV_SCAN_MARKERS):
            continue
        source_file = str(path.relative_to(project_dir)).replace("\\", "/")
        from_path = from_path_for_file(source_file, file_routes)

        if suffix == ".vue":
            template = extract_template_block(text)
            if template is not None:
                template_text, template_start = template
                t_edges, t_gaps = extract_template_navigation(
                    template_text,
                    template_start,
                    text,
                    source_file,
                    from_path,
                    project_dir=project_dir,
                    aliases=aliases,
                    route_names=route_names,
                )
                add_edges(t_edges, t_gaps)

            for attrs, body, line_offset in extract_script_blocks(text):
                synthetic = Path(f"__vue_script__{_script_suffix(attrs)}")
                parsed = parse_js_ts(synthetic, source=body)
                if not parsed.ok or parsed.root is None:
                    gaps.append(
                        JourneyGap(
                            message=f"script parse failed for {source_file}: {parsed.detail}",
                            source_file=source_file,
                            confidence=Confidence.LOW,
                        )
                    )
                    continue
                s_edges, s_gaps = extract_nav_from_parse(
                    parsed,
                    source_file,
                    from_path,
                    project_dir=project_dir,
                    aliases=aliases,
                    route_names=route_names,
                    line_offset=line_offset,
                )
                add_edges(s_edges, s_gaps)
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
        n_edges, n_gaps = extract_nav_from_parse(
            parsed,
            source_file,
            from_path,
            project_dir=project_dir,
            aliases=aliases,
            route_names=route_names,
        )
        add_edges(n_edges, n_gaps)

    # Route-record redirects are navigation too.
    for from_url, kind, value, source_file, line in route_data.redirects:
        target: str | None
        if kind == "name":
            target = route_names.get(value)
        else:
            target = value
        if target is None:
            gaps.append(
                JourneyGap(
                    message=f"redirect target route name not found: {value}",
                    source_file=source_file,
                    source_line=line,
                    confidence=Confidence.MEDIUM,
                )
            )
            continue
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


class VueRouterExtractor:
    """Vue Router plugin — route config TS/JS + Vue SFC navigation."""

    framework = "vue-router"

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
                "route_names": str(len(route_data.names)),
            },
        )
