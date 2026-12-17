"""Remix journey plugin — filesystem routes + React/Remix navigation.

Route table:
- ``app/routes`` flat and nested file conventions (``_index``, pathless
  ``_auth``, layout opt-out ``concerts_``, dynamic ``$slug``, splat ``$``)
- Parent route files become layouts; ``app/root.tsx`` is the fallback shell

Navigation:
- ``Link`` / ``NavLink`` ``to``, ``Form`` ``action``, internal ``<a href>``
- ``navigate(...)`` from ``useNavigate`` and ``redirect(...)`` in loaders/actions
- shared expression resolution (literals, templates, path objects, consts,
  conditional branches); dynamic targets soften against the route table
"""

from __future__ import annotations

import json
import re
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

SOURCE_EXTENSIONS = (".tsx", ".jsx", ".ts", ".js", ".mjs", ".cjs")
NAV_SCAN_MARKERS = (
    "<Link",
    "<NavLink",
    "<Form",
    "redirect(",
    "navigate(",
    "href=",
    " to=",
    "to=",
)
LINK_TAGS = frozenset({"Link", "NavLink"})
ROUTER_METHODS = {"navigate", "redirect"}
_ASSET_SUFFIXES = (
    ".png", ".jpg", ".jpeg", ".gif", ".svg", ".ico", ".webp", ".css",
    ".js", ".mjs", ".map", ".woff", ".woff2", ".ttf", ".otf", ".mp4",
    ".webm", ".pdf",
)
_IDENTIFIER_TYPES = {
    "identifier",
    "shorthand_property_identifier",
    "shorthand_property_identifier_pattern",
}


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


def normalize_url_path(path: str) -> str:
    path = path.split("?", 1)[0].split("#", 1)[0]
    path = re.sub(r"/{2,}", "/", path.strip())
    if not path.startswith("/"):
        path = "/" + path
    if len(path) > 1 and path.endswith("/"):
        path = path.rstrip("/")
    return path or "/"


def find_routes_dir(project_dir: Path) -> Path | None:
    project_dir = project_dir.resolve()
    for rel in ("app/routes", "routes"):
        candidate = project_dir / rel
        if candidate.is_dir():
            return candidate.resolve()
    return None


def find_root_route(project_dir: Path) -> str | None:
    project_dir = project_dir.resolve()
    for ext in SOURCE_EXTENSIONS:
        candidate = project_dir / "app" / f"root{ext}"
        if candidate.is_file():
            return str(candidate.relative_to(project_dir)).replace("\\", "/")
    return None


def _is_group_segment(name: str) -> bool:
    return len(name) >= 2 and name.startswith("(") and name.endswith(")")


def _is_dynamic_segment(part: str) -> bool:
    return part.startswith("$") or part == "*"


def file_to_route_url(rel: Path) -> tuple[str, bool, bool] | None:
    """Map an ``app/routes``-relative file → ``(url, is_index, is_wildcard)``."""
    stem = rel.stem
    if stem in {"root"}:
        return None
    parts = [p for p in rel.parent.parts if p and p != "."]
    parts.extend(p for p in stem.split(".") if p)

    segments: list[str] = []
    has_index = False
    for part in parts:
        if part == "_index" or part == "index":
            has_index = True
            continue
        if part.startswith("_") and len(part) > 1:
            # Pathless layout segment: affects nesting, never the URL.
            continue
        if part.endswith("_") and len(part) > 1:
            part = part[:-1]
        if not part:
            continue
        if part == "$":
            segments.append("*")
        else:
            segments.append(part)

    pathless_only = bool(parts) and not segments and not has_index
    if pathless_only:
        return None
    if not segments:
        return ("/", True, False)
    if segments == ["*"]:
        return ("*", False, True)
    url = "/" + "/".join(segments)
    is_wildcard = any(seg == "*" for seg in segments)
    return (url, has_index or False, is_wildcard)


def collect_layouts(routes_root: Path, route_file: Path, project_dir: Path) -> list[str]:
    """Nearest parent route layout files, falling back to ``app/root.tsx``."""
    routes_root = routes_root.resolve()
    rel = route_file.resolve().relative_to(routes_root)
    parts = [p for p in rel.parent.parts if p and p != "."]
    parts.extend(p for p in rel.stem.split(".") if p)
    route_resolved = route_file.resolve()
    layouts: list[str] = []

    # Flat/directory parents: blog.$slug → blog.tsx, _auth.login → _auth.tsx.
    clean_parts = list(parts)
    if clean_parts and clean_parts[-1] in {"_index", "index"}:
        clean_parts = clean_parts[:-1]
    for cut in range(len(clean_parts), 0, -1):
        stem = ".".join(clean_parts[:cut])
        for ext in SOURCE_EXTENSIONS:
            candidate = routes_root / f"{stem}{ext}"
            if candidate.is_file() and candidate.resolve() != route_resolved:
                try:
                    layouts.append(
                        str(candidate.relative_to(project_dir)).replace("\\", "/")
                    )
                except ValueError:
                    pass
                break

    # Parent route.tsx in a nested directory convention.
    current = route_file.parent.resolve()
    while current != routes_root and current.parent != current:
        for ext in SOURCE_EXTENSIONS:
            candidate = current / f"route{ext}"
            if candidate.is_file() and candidate.resolve() != route_resolved:
                try:
                    layouts.append(
                        str(candidate.relative_to(project_dir)).replace("\\", "/")
                    )
                except ValueError:
                    pass
                break
        current = current.parent

    deduped: list[str] = []
    for layout in layouts:
        if layout not in deduped and layout != str(
            route_file.relative_to(project_dir)
        ).replace("\\", "/"):
            deduped.append(layout)
    if not deduped:
        root_route = find_root_route(project_dir)
        if root_route:
            deduped.append(root_route)
    return deduped


def _confidence_for_url(url: str) -> Confidence:
    if "$" in url or "*" in url:
        return Confidence.MEDIUM
    return Confidence.HIGH


def extract_filesystem_routes(
    project_dir: Path,
    routes_dir: Path | None = None,
) -> tuple[list[RouteNode], list[JourneyGap]]:
    project_dir = project_dir.resolve()
    root = routes_dir or find_routes_dir(project_dir)
    routes: list[RouteNode] = []
    gaps: list[JourneyGap] = []
    if root is None:
        gaps.append(
            JourneyGap(
                message="no Remix app/routes directory found",
                confidence=Confidence.LOW,
            )
        )
        return routes, gaps
    root = root.resolve()
    seen_urls: dict[str, str] = {}
    files: list[tuple[Path, Path, tuple[str, bool, bool], bool]] = []
    index_urls: set[str] = set()
    for path in iter_files(root):
        if path.suffix not in SOURCE_EXTENSIONS:
            continue
        if ".test." in path.name or ".spec." in path.name or path.name.endswith(".d.ts"):
            continue
        rel = path.relative_to(root)
        mapped = file_to_route_url(rel)
        if mapped is None:
            continue
        url_path, is_index, is_wildcard = mapped
        if url_path != "*":
            url_path = normalize_url_path(url_path)
        own_index = rel.stem in {"_index", "index"} or rel.stem.endswith("._index") or rel.stem.endswith(".index")
        if own_index:
            index_urls.add(url_path)
        files.append((path, rel, (url_path, is_index, is_wildcard), own_index))

    for path, rel, mapped, own_index in files:
        url_path, is_index, is_wildcard = mapped
        # A parent layout route file shares its URL with a *_index child; the
        # index child owns the leaf, the parent stays the layout.
        if url_path in index_urls and not own_index:
            continue
        if url_path != "/":
            is_index = own_index or "$" in url_path or is_index
        source_file = str(path.relative_to(project_dir)).replace("\\", "/")
        if url_path in seen_urls:
            gaps.append(
                JourneyGap(
                    message=(
                        f"duplicate URL {url_path}: {source_file} "
                        f"conflicts with {seen_urls[url_path]}"
                    ),
                    source_file=source_file,
                    confidence=Confidence.MEDIUM,
                )
            )
            continue
        seen_urls[url_path] = source_file
        layouts = collect_layouts(root, path, project_dir)
        routes.append(
            RouteNode(
                url_path=url_path,
                component=source_file,
                source_file=source_file,
                source_line=1,
                is_index=is_index,
                is_wildcard=is_wildcard,
                layout=layouts[0] if layouts else None,
                confidence=_confidence_for_url(url_path),
                source=RouteSource.FILESYSTEM,
            )
        )
    return routes, gaps


def extract_routes(
    project_dir: Path,
) -> tuple[list[RouteNode], list[JourneyGap], dict[str, str]]:
    project_dir = project_dir.resolve()
    root = find_routes_dir(project_dir)
    routes, gaps = extract_filesystem_routes(project_dir, root)
    return routes, gaps, {
        "route_source": "filesystem",
        "dynamic_form": "remix",
        "routes_dir": (
            str(root.relative_to(project_dir)).replace("\\", "/") if root else ""
        ),
    }


# ---------------------------------------------------------------------------
# Dynamic matching
# ---------------------------------------------------------------------------


def _route_regex(route: str) -> re.Pattern[str]:
    parts = [p for p in route.strip("/").split("/") if p]
    body: list[str] = []
    for part in parts:
        if part == "*":
            body.append(r"(?:/.*)?")
        elif part.startswith("$"):
            body.append(r"/[^/]+")
        else:
            body.append("/" + re.escape(part))
    return re.compile("^" + "".join(body) + "/?$")


def match_route_pattern(target: str, known_routes: set[str]) -> str | None:
    if target in known_routes:
        return target
    target_parts = [p for p in target.strip("/").split("/") if p]
    best: str | None = None
    best_literals = -1
    ambiguous = False
    for route in known_routes:
        route_parts = [p for p in route.strip("/").split("/") if p]
        i = 0
        literals = 0
        matched = True
        for ri, rp in enumerate(route_parts):
            if rp == "*":
                if ri != len(route_parts) - 1:
                    matched = False
                    break
                i = len(target_parts)
                break
            if i >= len(target_parts):
                matched = False
                break
            tp = target_parts[i]
            if rp.startswith("$"):
                i += 1
                continue
            if rp != tp:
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
    path = normalize_url_path(raw.split("?", 1)[0])
    if "${" not in path:
        return path
    matches = [r for r in known_routes if _route_regex(r).match(path)]
    if not matches:
        return None
    matches.sort(
        key=lambda r: (
            -sum(1 for p in r.split("/") if p and not _is_dynamic_segment(p)),
            r,
        )
    )
    return matches[0]


# ---------------------------------------------------------------------------
# Expression resolution
# ---------------------------------------------------------------------------


def _rel_posix(path: Path, project_dir: Path) -> str:
    try:
        return str(path.resolve().relative_to(project_dir.resolve())).replace("\\", "/")
    except ValueError:
        return str(path)


def load_path_aliases(project_dir: Path) -> tuple[Path, list[tuple[str, list[str]]]]:
    project_dir = project_dir.resolve()
    for name in ("tsconfig.json", "jsconfig.json"):
        candidate = project_dir / name
        if not candidate.is_file():
            continue
        try:
            data = json.loads(candidate.read_text(encoding="utf-8"))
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
    return project_dir, [("~/*", ["app/*"]), ("@/*", ["app/*"])]


def _candidate_files(base: Path) -> list[Path]:
    if base.suffix and base.is_file():
        return [base]
    candidates: list[Path] = []
    if base.suffix:
        candidates.append(base)
    candidates.extend(Path(str(base) + ext) for ext in SOURCE_EXTENSIONS)
    candidates.extend(base / f"index{ext}" for ext in SOURCE_EXTENSIONS)
    return candidates


def resolve_module_path(
    project_dir: Path,
    source_file: Path | str,
    module: str,
    *,
    base: Path | None = None,
    aliases: list[tuple[str, list[str]]] | None = None,
) -> str | None:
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
        for key in ("pathname", "path", "to", "href"):
            if key in props:
                return resolve_nav_targets(
                    source_bytes, props[key], parsed, project_dir, source_file,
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
                    aliases=aliases, depth=depth + 1,
                )
        return []
    return []


# ---------------------------------------------------------------------------
# Navigation
# ---------------------------------------------------------------------------


def _jsx_name(source_bytes: bytes, node: Any) -> str | None:
    for child in node.children:
        if child.type == "identifier":
            return node_text(source_bytes, child)
        if child.type == "member_expression":
            return node_text(source_bytes, child)
    return None


def _jsx_has_attr(source_bytes: bytes, node: Any, attr_name: str) -> bool:
    for child in node.children:
        if child.type != "jsx_attribute":
            continue
        for part in child.children:
            if part.type == "property_identifier" and node_text(source_bytes, part) == attr_name:
                return True
    return False


def _jsx_attr_string(source_bytes: bytes, node: Any, attr_name: str) -> str | None:
    for child in node.children:
        if child.type != "jsx_attribute":
            continue
        name = None
        for part in child.children:
            if part.type == "property_identifier":
                name = node_text(source_bytes, part)
            elif name == attr_name and part.type == "string":
                return string_literal_value(source_bytes, part)
    return None


def _jsx_attr_expression(source_bytes: bytes, node: Any, attr_name: str) -> Any | None:
    for child in node.children:
        if child.type != "jsx_attribute":
            continue
        name = None
        for part in child.children:
            if part.type == "property_identifier":
                name = node_text(source_bytes, part)
            elif name == attr_name and part.type == "jsx_expression":
                for inner in part.children:
                    if inner.type in {"{", "}"}:
                        continue
                    return inner
    return None


def _call_args(call: Any) -> list[Any]:
    args = next((c for c in call.children if c.type == "arguments"), None)
    if args is None:
        return []
    return [c for c in args.children if c.type not in {"(", ")", ","}]


def _collect_navigate_vars(parsed: JsParseResult) -> set[str]:
    names = {"navigate"}
    if not parsed.ok or parsed.root is None:
        return names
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
            if (
                ident
                and init is not None
                and init.type == "call_expression"
                and init.children
                and init.children[0].type == "identifier"
                and node_text(source_bytes, init.children[0]) == "useNavigate"
            ):
                names.add(ident)
        for child in node.children:
            walk(child)

    walk(parsed.root)
    return names


def extract_nav_from_parse(
    parsed: JsParseResult,
    source_file: str,
    from_path: str | None,
    *,
    project_dir: Path | None = None,
    aliases: list[tuple[str, list[str]]] | None = None,
) -> tuple[list[NavEdge], list[JourneyGap]]:
    if not parsed.ok or parsed.root is None:
        return [], []
    source_bytes = parsed.source_bytes
    imports = extract_imports(parsed)
    bindings = extract_import_bindings(parsed)
    link_tags = set(LINK_TAGS)
    redirect_names = {"redirect"}
    navigate_vars = _collect_navigate_vars(parsed)
    for local, binding in bindings.items():
        if binding.module in {"@remix-run/react", "@remix-run/node", "react-router", "react-router-dom"}:
            if binding.imported in {"Link", "NavLink"}:
                link_tags.add(local)
            if binding.imported == "redirect":
                redirect_names.add(local)
            if binding.imported == "useNavigate":
                navigate_vars.add(local)
    edges: list[NavEdge] = []
    gaps: list[JourneyGap] = []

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
        if not value or value.lower().startswith(
            ("http://", "https://", "mailto:", "tel:", "javascript:", "data:", "//")
        ):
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
        edges.append(
            NavEdge(
                from_path=from_path,
                to_path=normalize_url_path(value) if "${" not in value else value,
                source_file=source_file,
                source_line=line,
                kind=kind,
                confidence=Confidence.HIGH,
            )
        )

    def emit_expr(expr: Any, kind: str, line: int, msg: str, *, gap_on_fail: bool = True) -> None:
        targets = resolve_nav_targets(
            source_bytes, expr, parsed, project_dir, source_file, aliases=aliases
        )
        if targets:
            for target in targets:
                emit(target, kind, line, gap=False)
        elif gap_on_fail:
            gaps.append(
                JourneyGap(
                    message=msg,
                    source_file=source_file,
                    source_line=line,
                    confidence=Confidence.LOW,
                )
            )

    def handle_jsx(node: Any) -> None:
        name = _jsx_name(source_bytes, node)
        if not name:
            return
        line = node.start_point[0] + 1
        if name in link_tags:
            raw = _jsx_attr_string(source_bytes, node, "to")
            if raw is not None:
                emit(raw, "link", line, f"dynamic {name} to unresolved")
            else:
                expr = _jsx_attr_expression(source_bytes, node, "to")
                if expr is not None:
                    emit_expr(expr, "link", line, f"dynamic {name} to unresolved")
                elif _jsx_has_attr(source_bytes, node, "to"):
                    gaps.append(
                        JourneyGap(
                            message=f"dynamic {name} to unresolved",
                            source_file=source_file,
                            source_line=line,
                            confidence=Confidence.LOW,
                        )
                    )
            return
        if name == "Form":
            raw = _jsx_attr_string(source_bytes, node, "action")
            if raw is not None:
                emit(raw, "link", line)
            else:
                expr = _jsx_attr_expression(source_bytes, node, "action")
                if expr is not None:
                    emit_expr(expr, "link", line, "dynamic Form action unresolved", gap_on_fail=False)
            return
        if name == "a":
            raw = _jsx_attr_string(source_bytes, node, "href")
            if raw is not None:
                emit(raw, "anchor", line)
            else:
                expr = _jsx_attr_expression(source_bytes, node, "href")
                if expr is not None:
                    emit_expr(expr, "anchor", line, "dynamic anchor href unresolved", gap_on_fail=False)
            return

    def walk(node: Any) -> None:
        if node.type in {"jsx_self_closing_element", "jsx_opening_element"}:
            handle_jsx(node)
        if node.type == "call_expression" and node.children:
            callee = node.children[0]
            line = node.start_point[0] + 1
            if callee.type == "identifier":
                name = node_text(source_bytes, callee)
                args = _call_args(node)
                if name in navigate_vars:
                    if args:
                        emit_expr(args[0], "navigate", line, f"dynamic {name} target unresolved")
                    else:
                        gaps.append(
                            JourneyGap(
                                message=f"dynamic {name} target unresolved",
                                source_file=source_file,
                                source_line=line,
                                confidence=Confidence.LOW,
                            )
                        )
                elif name in redirect_names:
                    if args:
                        emit_expr(args[0], "redirect", line, f"dynamic {name} target unresolved")
                    else:
                        gaps.append(
                            JourneyGap(
                                message=f"dynamic {name} target unresolved",
                                source_file=source_file,
                                source_line=line,
                                confidence=Confidence.LOW,
                            )
                        )
            elif callee.type == "member_expression":
                parts = [
                    c for c in callee.children
                    if c.type in {"identifier", "property_identifier"}
                ]
                if parts and node_text(source_bytes, parts[-1]) in ROUTER_METHODS:
                    method = node_text(source_bytes, parts[-1])
                    args = _call_args(node)
                    kind = "redirect" if method == "redirect" else "navigate"
                    if args:
                        emit_expr(args[0], kind, line, f"dynamic {method} target unresolved")
        for child in node.children:
            walk(child)

    walk(parsed.root)
    return edges, gaps


def iter_nav_candidate_files(project_dir: Path) -> list[Path]:
    files: list[Path] = []
    for path in iter_files(project_dir):
        if path.suffix not in SOURCE_EXTENSIONS:
            continue
        if ".test." in path.name or ".spec." in path.name:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if any(marker in text for marker in NAV_SCAN_MARKERS):
            files.append(path)
    return files


def extract_navigation(
    project_dir: Path,
    routes: list[RouteNode] | tuple[RouteNode, ...],
) -> tuple[list[NavEdge], list[JourneyGap]]:
    project_dir = project_dir.resolve()
    file_routes = build_file_route_index(routes)
    known_routes = {route.url_path for route in routes}
    _base, aliases = load_path_aliases(project_dir)
    edges: list[NavEdge] = []
    gaps: list[JourneyGap] = []
    seen: set[tuple[str | None, str, str, str]] = set()

    for abs_path in iter_nav_candidate_files(project_dir):
        source_file = _rel_posix(abs_path, project_dir)
        parsed = parse_js_ts(abs_path)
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
        file_edges, file_gaps = extract_nav_from_parse(
            parsed,
            source_file,
            from_path,
            project_dir=project_dir,
            aliases=aliases,
        )
        gaps.extend(file_gaps)
        for edge in file_edges:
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
    return edges, gaps


class RemixExtractor:
    """Remix plugin — filesystem routes + Link/Form/navigate/redirect navigation."""

    framework = "remix"

    def extract(
        self,
        project_dir: Path,
        detection: FrameworkDetection,
    ) -> JourneyGraph:
        del detection
        project_dir = project_dir.resolve()
        routes, gaps, meta = extract_routes(project_dir)
        edges, nav_gaps = extract_navigation(project_dir, routes)
        gaps.extend(nav_gaps)
        return JourneyGraph(
            framework=self.framework,
            project_root=project_dir,
            routes=tuple(routes),
            edges=tuple(edges),
            gaps=tuple(gaps),
            meta={
                **meta,
                "parser": "tree_sitter",
                "edges": str(len(edges)),
            },
        )
