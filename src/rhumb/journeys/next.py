"""Next.js journey plugin — App/Pages Router filesystem routes + parse_js nav.

Route discovery:
- App Router: ``app/`` or ``src/app/`` ``page.{tsx,ts,jsx,js}`` files.
  Route groups ``(marketing)`` are omitted; private ``_folder`` and parallel
  ``@slot`` / intercepting ``(.)foo`` folders are not route URLs. Dynamic
  segments keep Next notation (``[id]``, ``[...slug]``, ``[[...slug]]``).
- Pages Router: ``pages/`` or ``src/pages/`` page files (``api/`` and Next's
  ``_app``/``_document``/``_error`` special files excluded).

Navigation:
- ``next/link`` ``<Link href>`` (including import aliases)
- ``next/navigation`` / ``next/router`` ``router.push|replace`` and
  ``redirect`` / ``permanentRedirect``
- internal ``<a href>`` anchors and pass-through component ``href`` props
  (e.g. ``<NavRow href="/tools/" />``)
- static array nav records ``{label, href}``

Unresolved dynamic targets are reported as gaps; no edges are guessed.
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

SOURCE_EXTENSIONS = (".tsx", ".ts", ".jsx", ".js", ".mjs", ".cjs")
EXTRA_SKIP = frozenset({".next"})
NAV_SCAN_MARKERS = (
    "next/link",
    "next/navigation",
    "next/router",
    "<Link",
    "href=",
    "router.push",
    "router.replace",
    "redirect(",
    "permanentRedirect(",
    "useRouter(",
)
LINK_TAGS = frozenset({"Link"})
ROUTER_METHODS = {"push", "replace"}
REDIRECT_NAMES = frozenset({"redirect", "permanentRedirect"})
PAGES_SPECIAL_STEMS = frozenset({"404", "500"})
_TEMPLATE_INTERP_RE = re.compile(r"\$\{[^}]+\}")
_ASSET_SUFFIXES = (
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".svg",
    ".ico",
    ".webp",
    ".avif",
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


# ---------------------------------------------------------------------------
# Route discovery
# ---------------------------------------------------------------------------


def _is_group_segment(name: str) -> bool:
    return len(name) >= 2 and name.startswith("(") and name.endswith(")") and "." not in name


def _is_intercepting_segment(name: str) -> bool:
    return name.startswith(("(.)", "(..)", "(...)"))


def _is_parallel_segment(name: str) -> bool:
    return name.startswith("@")


def _is_private_segment(name: str) -> bool:
    return name.startswith("_")


def _is_dynamic_segment(name: str) -> bool:
    return name.startswith("[") and name.endswith("]")


def _is_catch_all_segment(name: str) -> bool:
    return name.startswith("[...") or name.startswith("[[...")


def find_next_roots(project_dir: Path) -> dict[str, Path | None]:
    """Locate ``app/``/``src/app/`` and ``pages/``/``src/pages/`` roots."""
    project_dir = project_dir.resolve()
    app_root = next(
        (
            candidate
            for candidate in (project_dir / "app", project_dir / "src" / "app")
            if candidate.is_dir()
        ),
        None,
    )
    pages_root = next(
        (
            candidate
            for candidate in (project_dir / "pages", project_dir / "src" / "pages")
            if candidate.is_dir()
        ),
        None,
    )
    return {
        "app": app_root.resolve() if app_root else None,
        "pages": pages_root.resolve() if pages_root else None,
    }


def app_file_to_route_url(rel: Path) -> tuple[str, bool, bool] | None:
    """Map App Router ``app/``-relative page file → ``(url, is_index, is_wildcard)``.

    Returns ``None`` for non-``page`` files (layouts, loading, error, route
    handlers, not-found) and private / parallel / intercepting paths.
    """
    if rel.stem != "page":
        return None
    segments: list[str] = []
    for part in rel.parent.parts:
        if not part or part == ".":
            continue
        if _is_group_segment(part):
            continue
        if (
            _is_parallel_segment(part)
            or _is_intercepting_segment(part)
            or _is_private_segment(part)
        ):
            return None
        segments.append(part)
    if not segments:
        return ("/", True, False)
    url = "/" + "/".join(segments)
    is_wildcard = any(_is_catch_all_segment(part) for part in segments)
    return (url, False, is_wildcard)


def pages_file_to_route_url(rel: Path) -> tuple[str, bool, bool] | None:
    """Map Pages Router ``pages/``-relative file → ``(url, is_index, is_wildcard)``."""
    stem = rel.stem
    if stem.startswith("_") or stem in PAGES_SPECIAL_STEMS:
        return None
    parts = [part for part in rel.parent.parts if part and part != "."]
    if parts and parts[0] == "api":
        return None
    segments = list(parts)
    is_index = stem == "index"
    if not is_index:
        segments.append(stem)
    if not segments:
        return ("/", True, False)
    url = "/" + "/".join(segments)
    is_wildcard = any(_is_catch_all_segment(part) for part in segments)
    return (url, is_index, is_wildcard)


def collect_app_layouts(
    app_root: Path, route_file: Path, project_dir: Path
) -> list[str]:
    """All App Router ``layout.*`` files from route dir up to app root (nearest first)."""
    layouts: list[str] = []
    current = route_file.parent.resolve()
    root = app_root.resolve()
    while True:
        for ext in SOURCE_EXTENSIONS:
            candidate = current / f"layout{ext}"
            if candidate.is_file():
                layouts.append(
                    str(candidate.relative_to(project_dir)).replace("\\", "/")
                )
                break
        if current == root or current.parent == current:
            break
        current = current.parent
    return layouts


def find_pages_app_layout(pages_root: Path, project_dir: Path) -> str | None:
    """Pages Router ``_app.*`` shell (shared layout for every page)."""
    for ext in SOURCE_EXTENSIONS:
        candidate = pages_root / f"_app{ext}"
        if candidate.is_file():
            return str(candidate.relative_to(project_dir)).replace("\\", "/")
    return None


def _route_confidence(url: str) -> Confidence:
    if "[" in url:
        return Confidence.MEDIUM
    return Confidence.HIGH


def extract_app_routes(
    project_dir: Path,
    app_root: Path | None = None,
    *,
    seen_urls: dict[str, str] | None = None,
) -> tuple[list[RouteNode], list[JourneyGap]]:
    """Walk an App Router root and build filesystem ``RouteNode`` rows."""
    project_dir = project_dir.resolve()
    root = (app_root or find_next_roots(project_dir)["app"])
    seen = seen_urls if seen_urls is not None else {}
    routes: list[RouteNode] = []
    gaps: list[JourneyGap] = []
    if root is None:
        return routes, gaps
    root = root.resolve()

    for path in iter_files(root, extra_skip=EXTRA_SKIP):
        if path.suffix not in SOURCE_EXTENSIONS or path.stem != "page":
            continue
        rel = path.relative_to(root)
        source_file = str(path.relative_to(project_dir)).replace("\\", "/")

        parent_parts = [part for part in rel.parent.parts if part and part != "."]
        parallel = [part for part in parent_parts if _is_parallel_segment(part)]
        if parallel:
            gaps.append(
                JourneyGap(
                    message=f"parallel route slot @{parallel[0].lstrip('@')} not modeled: {source_file}",
                    source_file=source_file,
                    confidence=Confidence.MEDIUM,
                )
            )
            continue
        intercepting = [part for part in parent_parts if _is_intercepting_segment(part)]
        if intercepting:
            gaps.append(
                JourneyGap(
                    message=f"intercepting route {intercepting[0]} not modeled: {source_file}",
                    source_file=source_file,
                    confidence=Confidence.MEDIUM,
                )
            )
            continue
        if any(_is_private_segment(part) for part in parent_parts):
            continue

        mapped = app_file_to_route_url(rel)
        if mapped is None:
            continue
        url_path, is_index, is_wildcard = mapped

        if url_path in seen:
            gaps.append(
                JourneyGap(
                    message=(
                        f"duplicate URL {url_path}: {source_file} "
                        f"conflicts with {seen[url_path]}"
                    ),
                    source_file=source_file,
                    confidence=Confidence.MEDIUM,
                )
            )
            continue
        seen[url_path] = source_file

        layouts = collect_app_layouts(root, path, project_dir)
        routes.append(
            RouteNode(
                url_path=url_path,
                component=source_file,
                source_file=source_file,
                source_line=1,
                is_index=is_index,
                is_wildcard=is_wildcard,
                layout=layouts[0] if layouts else None,
                confidence=_route_confidence(url_path),
                source=RouteSource.FILESYSTEM,
            )
        )

    return routes, gaps


def extract_pages_routes(
    project_dir: Path,
    pages_root: Path | None = None,
    *,
    seen_urls: dict[str, str] | None = None,
) -> tuple[list[RouteNode], list[JourneyGap]]:
    """Walk a Pages Router root and build filesystem ``RouteNode`` rows."""
    project_dir = project_dir.resolve()
    root = (pages_root or find_next_roots(project_dir)["pages"])
    seen = seen_urls if seen_urls is not None else {}
    routes: list[RouteNode] = []
    gaps: list[JourneyGap] = []
    if root is None:
        return routes, gaps
    root = root.resolve()
    app_layout = find_pages_app_layout(root, project_dir)

    for path in iter_files(root, extra_skip=EXTRA_SKIP):
        if path.suffix not in SOURCE_EXTENSIONS:
            continue
        rel = path.relative_to(root)
        source_file = str(path.relative_to(project_dir)).replace("\\", "/")

        mapped = pages_file_to_route_url(rel)
        if mapped is None:
            continue
        url_path, is_index, is_wildcard = mapped

        if url_path in seen:
            gaps.append(
                JourneyGap(
                    message=(
                        f"duplicate URL {url_path}: {source_file} "
                        f"conflicts with {seen[url_path]}"
                    ),
                    source_file=source_file,
                    confidence=Confidence.MEDIUM,
                )
            )
            continue
        seen[url_path] = source_file

        routes.append(
            RouteNode(
                url_path=url_path,
                component=source_file,
                source_file=source_file,
                source_line=1,
                is_index=is_index,
                is_wildcard=is_wildcard,
                layout=app_layout,
                confidence=_route_confidence(url_path),
                source=RouteSource.FILESYSTEM,
            )
        )

    return routes, gaps


def extract_routes(
    project_dir: Path,
) -> tuple[list[RouteNode], list[JourneyGap], dict[str, str]]:
    """Discover App Router + Pages Router routes for one Next project."""
    project_dir = project_dir.resolve()
    roots = find_next_roots(project_dir)
    app_root = roots["app"]
    pages_root = roots["pages"]
    meta: dict[str, str] = {
        "dynamic_form": "next",
        "route_source": "filesystem",
        "app_dir": (
            str(app_root.relative_to(project_dir)).replace("\\", "/")
            if app_root
            else ""
        ),
        "pages_dir": (
            str(pages_root.relative_to(project_dir)).replace("\\", "/")
            if pages_root
            else ""
        ),
    }
    routes: list[RouteNode] = []
    gaps: list[JourneyGap] = []
    seen: dict[str, str] = {}

    if app_root is not None:
        app_routes, app_gaps = extract_app_routes(project_dir, app_root, seen_urls=seen)
        routes.extend(app_routes)
        gaps.extend(app_gaps)
    if pages_root is not None:
        page_routes, page_gaps = extract_pages_routes(
            project_dir, pages_root, seen_urls=seen
        )
        routes.extend(page_routes)
        gaps.extend(page_gaps)

    if app_root is None and pages_root is None:
        gaps.append(
            JourneyGap(
                message="no Next.js app/ or pages/ directory found",
                confidence=Confidence.LOW,
            )
        )
    return routes, gaps, meta


# ---------------------------------------------------------------------------
# URL normalization and dynamic matching
# ---------------------------------------------------------------------------


def normalize_url_path(path: str) -> str:
    """Strip query/hash, collapse duplicate/trailing slashes (except root)."""
    path = path.split("?", 1)[0].split("#", 1)[0]
    path = re.sub(r"/{2,}", "/", path.strip())
    if not path.startswith("/"):
        path = "/" + path
    if len(path) > 1 and path.endswith("/"):
        path = path.rstrip("/")
    return path or "/"


def _looks_external(value: str) -> bool:
    lowered = value.lower()
    return (
        lowered.startswith(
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
    )


def _route_regex(route: str) -> re.Pattern[str]:
    parts = [part for part in route.strip("/").split("/") if part]
    body: list[str] = []
    for part in parts:
        if _is_catch_all_segment(part):
            if part.startswith("[[..."):
                body.append(r"(?:/.*)?")
            else:
                body.append(r"/.+")
        elif _is_dynamic_segment(part):
            body.append(r"/[^/]+")
        else:
            body.append("/" + re.escape(part))
    return re.compile("^" + "".join(body) + "/?$")


def match_next_route(target: str, known_routes: set[str]) -> str | None:
    """Map a concrete literal onto a Next dynamic route pattern.

    ``/tools/tool_123`` → ``/tools/[id]``. Equal segment count for single
    dynamic segments; catch-all ``[...slug]`` matches one+ remaining segments,
    optional catch-all ``[[...slug]]`` matches zero or more. Most literal
    segments wins; ties are ambiguous and return ``None``.
    """
    if target in known_routes:
        return target
    target_parts = [part for part in target.strip("/").split("/") if part]
    best: str | None = None
    best_literals = -1
    ambiguous = False

    for route in known_routes:
        if route == "*":
            continue
        route_parts = [part for part in route.strip("/").split("/") if part]
        i = 0
        literals = 0
        matched = True
        for ri, route_part in enumerate(route_parts):
            if _is_catch_all_segment(route_part):
                if ri != len(route_parts) - 1:
                    matched = False
                    break
                remaining = target_parts[i:]
                if route_part.startswith("[[..."):
                    pass
                elif not remaining:
                    matched = False
                    break
                i = len(target_parts)
                break
            if i >= len(target_parts):
                matched = False
                break
            target_part = target_parts[i]
            if _is_dynamic_segment(route_part):
                if not target_part:
                    matched = False
                    break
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
    """Map a template path like ``/tools/${id}`` → ``/tools/[id]``."""
    path = normalize_url_path(raw.split("?", 1)[0])
    if "${" not in path:
        return path
    matches: list[str] = []
    for route in known_routes:
        if route == "*":
            continue
        if _route_regex(route).match(path):
            matches.append(route)
    if not matches:
        return None
    matches.sort(key=lambda item: (-sum(1 for p in item.split("/") if p and not p.startswith("[")), item))
    return matches[0]


def _resolve_relative_href(raw: str, from_path: str | None) -> str | None:
    if raw.startswith("/") or raw == "*":
        return raw
    if from_path is None:
        return None
    if not raw.startswith(("./", "../")):
        raw = "./" + raw.lstrip("/")
    base_parts = [] if from_path == "/" else from_path.strip("/").split("/")[:-1]
    for part in raw.split("/"):
        if part in {"", "."}:
            continue
        if part == "..":
            if base_parts:
                base_parts.pop()
            continue
        base_parts.append(part)
    return "/" + "/".join(base_parts) if base_parts else "/"


# ---------------------------------------------------------------------------
# Expression / miss-path resolution
# ---------------------------------------------------------------------------


def _rel_posix(path: Path, project_dir: Path) -> str:
    try:
        return str(path.resolve().relative_to(project_dir.resolve())).replace("\\", "/")
    except ValueError:
        return str(path)


def _strip_jsonc(text: str) -> str:
    """Best-effort tsconfig JSONC: strip comments and trailing commas."""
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
    cleaned = "".join(out)
    cleaned = re.sub(r",\s*([}\]])", r"\1", cleaned)
    return cleaned


def load_path_aliases(project_dir: Path) -> tuple[Path, list[tuple[str, list[str]]]]:
    """Load tsconfig/jsconfig ``compilerOptions.paths`` aliases (``@/*`` etc.)."""
    for name in ("tsconfig.json", "jsconfig.json"):
        candidate = project_dir / name
        if not candidate.is_file():
            continue
        try:
            data = json.loads(_strip_jsonc(candidate.read_text(encoding="utf-8")))
        except (OSError, json.JSONDecodeError):
            continue
        options = data.get("compilerOptions") if isinstance(data, dict) else None
        if not isinstance(options, dict):
            return project_dir, []
        base_url = options.get("baseUrl")
        base = (project_dir / base_url).resolve() if isinstance(base_url, str) else project_dir
        raw_paths = options.get("paths")
        aliases: list[tuple[str, list[str]]] = []
        if isinstance(raw_paths, dict):
            for pattern, targets in raw_paths.items():
                if not isinstance(pattern, str) or not isinstance(targets, list):
                    continue
                cleaned = [t for t in targets if isinstance(t, str)]
                if cleaned:
                    aliases.append((pattern, cleaned))
        return base, aliases
    return project_dir, []


def _candidate_files(base: Path) -> list[Path]:
    if base.suffix and base.is_file():
        return [base]
    candidates: list[Path] = []
    if base.suffix:
        candidates.append(base)
    else:
        candidates.extend(base.with_suffix(ext) for ext in SOURCE_EXTENSIONS)
        candidates.extend(base / f"index{ext}" for ext in SOURCE_EXTENSIONS)
    return candidates


def resolve_next_module(
    project_dir: Path,
    source_file: Path | str,
    module: str,
    *,
    base: Path | None = None,
    aliases: list[tuple[str, list[str]]] | None = None,
) -> str | None:
    """Resolve relative or tsconfig-aliased module specifier to a real file."""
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


def _property_node(source_bytes: bytes, obj: Any, prop: str) -> Any | None:
    for child in obj.children:
        if child.type != "pair":
            continue
        key: str | None = None
        value_node = None
        for part in child.children:
            if part.type in {"property_identifier", "string"} and key is None:
                key = (
                    string_literal_value(source_bytes, part)
                    if part.type == "string"
                    else node_text(source_bytes, part)
                )
            elif key is not None and part.type not in {":", ",", "comment"}:
                value_node = part
        if key == prop and value_node is not None:
            return value_node
    return None


def _object_keys(source_bytes: bytes, obj: Any) -> set[str]:
    keys: set[str] = set()
    for child in obj.children:
        if child.type != "pair":
            continue
        for part in child.children:
            if part.type == "property_identifier":
                keys.add(node_text(source_bytes, part))
                break
            if part.type == "string":
                value = string_literal_value(source_bytes, part)
                if value is not None:
                    keys.add(value)
                break
    return keys


def _find_function_node(
    parsed: JsParseResult,
    name: str,
    *,
    default: bool = False,
) -> Any | None:
    if not parsed.ok or parsed.root is None:
        return None
    source_bytes = parsed.source_bytes

    # Top-level function declaration first.
    found: Any | None = None

    def walk(node: Any) -> None:
        nonlocal found
        if found is not None:
            return
        if node.type == "function_declaration":
            ident = node.child_by_field_name("name")
            name_text = node_text(source_bytes, ident) if ident is not None else None
            if (name_text == name) or (default and name_text is None):
                found = node
                return
        if node.type == "export_statement":
            raw = node_text(source_bytes, node).lstrip()
            if default and raw.startswith("export default"):
                for child in node.children:
                    if child.type in {"function_declaration", "function_expression", "arrow_function"}:
                        found = child
                        return
                    if child.type == "identifier":
                        node_name = node_text(source_bytes, child)
                        init = find_local_initializer(parsed, node_name)
                        if init is not None and init.type in {"arrow_function", "function_expression"}:
                            found = init
                            return
        for child in node.children:
            walk(child)

    walk(parsed.root)
    if found is not None:
        return found

    # `export const foo = () => ...` / local const arrow functions.
    init = find_exported_initializer(parsed, name) if not default else None
    if init is None:
        init = find_local_initializer(parsed, name)
    if init is not None and init.type in {"arrow_function", "function_expression"}:
        return init
    return None


def _function_return_nodes(parsed: JsParseResult, func: Any) -> list[Any]:
    source_bytes = parsed.source_bytes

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
        if node.type in {
            "function_declaration",
            "function_expression",
            "arrow_function",
            "method_definition",
        } and node is not body:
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


def _function_paths(
    project_dir: Path | None,
    source_file: str,
    parsed: JsParseResult,
    func: Any,
    *,
    aliases: list[tuple[str, list[str]]] | None,
    depth: int,
) -> list[str]:
    out: list[str] = []
    for expr in _function_return_nodes(parsed, func):
        out.extend(
            resolve_href_paths(
                parsed.source_bytes,
                expr,
                parsed,
                project_dir,
                source_file,
                aliases=aliases,
                depth=depth + 1,
            )
        )
    return out


def resolve_href_paths(
    source_bytes: bytes,
    expr: Any,
    parsed: JsParseResult,
    project_dir: Path | None,
    source_file: str,
    *,
    aliases: list[tuple[str, list[str]]] | None = None,
    depth: int = 0,
) -> list[str]:
    """Resolve an href / navigation argument expression to static path candidates."""
    if expr is None or depth > 8:
        return []

    def dedupe(values: list[str]) -> list[str]:
        return list(dict.fromkeys(v for v in values if v is not None))

    if expr.type == "string":
        value = string_literal_value(source_bytes, expr)
        return [value] if value is not None else []

    if expr.type == "template_string":
        raw = node_text(source_bytes, expr)
        if len(raw) >= 2 and raw[0] == "`" and raw[-1] == "`":
            raw = raw[1:-1]
        return [raw]

    if expr.type == "parenthesized_expression":
        inner = next(
            (c for c in expr.children if c.type not in {"(", ")"}), None
        )
        return resolve_href_paths(
            source_bytes, inner, parsed, project_dir, source_file,
            aliases=aliases, depth=depth + 1,
        ) if inner is not None else []

    if expr.type == "object":
        for key in ("pathname", "href", "to"):
            value_node = _property_node(source_bytes, expr, key)
            if value_node is not None:
                return resolve_href_paths(
                    source_bytes, value_node, parsed, project_dir, source_file,
                    aliases=aliases, depth=depth + 1,
                )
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
        out: list[str] = []
        for branch in branches:
            out.extend(
                resolve_href_paths(
                    source_bytes, branch, parsed, project_dir, source_file,
                    aliases=aliases, depth=depth + 1,
                )
            )
        return dedupe(out)

    if expr.type == "identifier":
        name = node_text(source_bytes, expr)
        local = find_local_initializer(parsed, name)
        if local is not None and local is not expr:
            got = resolve_href_paths(
                source_bytes, local, parsed, project_dir, source_file,
                aliases=aliases, depth=depth + 1,
            )
            if got:
                return got
        if project_dir is None:
            return []
        bindings = extract_import_bindings(parsed)
        binding = bindings.get(name)
        imports = extract_imports(parsed)
        resolve_file = lambda pdir, importer, module: resolve_next_module(
            pdir, importer, module, aliases=aliases
        )
        imported_name = (
            None
            if binding is not None and binding.kind == "default"
            else name
        )
        if binding is not None and binding.kind == "named":
            imported_name = binding.imported
        if binding is not None and binding.kind == "namespace":
            return []
        miss = follow_export(
            project_dir,
            Path(source_file),
            name,
            imports,
            resolve_file=resolve_file,
            imported_name=imported_name,
        )
        if miss.ok and miss.binding_node is not None and miss.parsed is not None:
            target_rel = (
                _rel_posix(miss.module_path, project_dir)
                if miss.module_path is not None
                else source_file
            )
            if miss.binding_node.type in {"arrow_function", "function_expression"}:
                return _function_paths(
                    project_dir, target_rel, miss.parsed, miss.binding_node,
                    aliases=aliases, depth=depth,
                )
            return resolve_href_paths(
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
            value_node = _property_node(source_bytes, local_obj, prop_name)
            if value_node is not None:
                return resolve_href_paths(
                    source_bytes, value_node, parsed, project_dir, source_file,
                    aliases=aliases, depth=depth + 1,
                )
        if project_dir is None:
            return []
        bindings = extract_import_bindings(parsed)
        binding = bindings.get(obj_name)
        imports = extract_imports(parsed)
        resolve_file = lambda pdir, importer, module: resolve_next_module(
            pdir, importer, module, aliases=aliases
        )
        imported_name = (
            binding.imported if binding is not None and binding.kind == "named" else obj_name
        )
        if binding is not None and binding.kind == "namespace":
            return []
        miss = follow_export(
            project_dir,
            Path(source_file),
            obj_name,
            imports,
            resolve_file=resolve_file,
            imported_name=imported_name,
        )
        if (
            miss.ok
            and miss.binding_node is not None
            and miss.parsed is not None
            and miss.binding_node.type == "object"
        ):
            value_node = _property_node(
                miss.parsed.source_bytes, miss.binding_node, prop_name
            )
            if value_node is not None:
                target_rel = (
                    _rel_posix(miss.module_path, project_dir)
                    if miss.module_path is not None
                    else source_file
                )
                return resolve_href_paths(
                    miss.parsed.source_bytes,
                    value_node,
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
        local_func = _find_function_node(parsed, func_name)
        if local_func is not None:
            return _function_paths(
                project_dir, source_file, parsed, local_func,
                aliases=aliases, depth=depth,
            )
        if project_dir is None:
            return []
        bindings = extract_import_bindings(parsed)
        binding = bindings.get(func_name)
        if binding is None:
            return []
        if binding.kind == "namespace":
            return []
        target = resolve_next_module(
            project_dir, Path(source_file), binding.module, aliases=aliases
        )
        if target is None:
            return []
        target_path = project_dir / target
        parsed_target = parse_js_ts(target_path)
        if not parsed_target.ok or parsed_target.root is None:
            return []
        imported_name = binding.imported if binding.kind == "named" else func_name
        func = _find_function_node(
            parsed_target,
            imported_name,
            default=binding.kind == "default",
        )
        if func is None:
            # default export const / arrow
            if binding.kind == "default":
                init = find_exported_initializer(parsed_target, None, default=True)
                if init is not None and init.type in {"arrow_function", "function_expression"}:
                    func = init
        if func is None:
            return []
        return _function_paths(
            project_dir, target, parsed_target, func,
            aliases=aliases, depth=depth,
        )

    return []


# ---------------------------------------------------------------------------
# Navigation extraction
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


def _router_vars(parsed: JsParseResult, hook_names: set[str]) -> set[str]:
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


def _router_method(
    source_bytes: bytes, call: Any, router_vars: set[str]
) -> str | None:
    if not call.children:
        return None
    callee = call.children[0]
    if callee.type != "member_expression":
        return None
    parts = [c for c in callee.children if c.type in {"identifier", "property_identifier"}]
    if len(parts) < 2:
        return None
    obj_name = node_text(source_bytes, parts[0])
    method = node_text(source_bytes, parts[-1])
    if obj_name not in router_vars or method not in ROUTER_METHODS:
        return None
    return method


def _nav_config_target(source_bytes: bytes, obj: Any) -> tuple[str, int] | None:
    keys = _object_keys(source_bytes, obj)
    if not (keys & {"label", "title", "name"}):
        return None
    for key in ("href", "to", "path"):
        node = _property_node(source_bytes, obj, key)
        if node is None or node.type not in {"string", "template_string"}:
            continue
        raw = string_literal_value(source_bytes, node)
        if raw is None or not raw.startswith(("/", "#/")):
            continue
        if _looks_external(raw):
            continue
        return raw, node.start_point[0] + 1
    return None


def extract_nav_from_parse(
    parsed: JsParseResult,
    source_file: str,
    from_path: str | None,
    *,
    project_dir: Path | None = None,
    aliases: list[tuple[str, list[str]]] | None = None,
) -> tuple[list[NavEdge], list[JourneyGap]]:
    """Extract Next.js navigation edges from one parsed file."""
    if not parsed.ok or parsed.root is None:
        return [], []

    source_bytes = parsed.source_bytes
    imports = extract_imports(parsed)
    bindings = extract_import_bindings(parsed)
    link_tags = set(LINK_TAGS)
    for local, module in imports.items():
        if module == "next/link":
            link_tags.add(local)
    hook_names = {"useRouter"}
    redirect_names = set(REDIRECT_NAMES)
    for local, binding in bindings.items():
        if binding.module in {"next/navigation", "next/router"} and binding.imported == "useRouter":
            hook_names.add(local)
        if binding.module == "next/navigation" and binding.imported in REDIRECT_NAMES:
            redirect_names.add(local)
    router_vars = _router_vars(parsed, hook_names)

    edges: list[NavEdge] = []
    gaps: list[JourneyGap] = []

    def emit_path(
        raw: str | None,
        kind: str,
        line: int,
        unresolved_msg: str | None = None,
        *,
        gap_on_unresolved: bool = True,
    ) -> None:
        if raw is None:
            if gap_on_unresolved and unresolved_msg:
                gaps.append(
                    JourneyGap(
                        message=unresolved_msg,
                        source_file=source_file,
                        source_line=line,
                        confidence=Confidence.LOW,
                    )
                )
            return
        value = raw.strip()
        if not value or _looks_external(value):
            return
        if value.startswith("#/") and not value.startswith("#/ "):
            value = value[1:]
        elif value.startswith("#"):
            return

        # Query/hash are not part of the route URL; template placeholders stay
        # when they are path segments so they can be softened to [param].
        value = value.split("?", 1)[0].split("#", 1)[0]
        if not value:
            return
        if value.lower().endswith(_ASSET_SUFFIXES):
            return

        confidence = Confidence.HIGH
        if "${" in value:
            # Keep the template for extract_navigation to soften against the
            # project's route table; direct parse callers get the raw target.
            pass
        elif value.startswith(("./", "../")) or (
            not value.startswith("/") and value != "*"
        ):
            resolved = _resolve_relative_href(value, from_path)
            if resolved is None:
                if gap_on_unresolved and unresolved_msg:
                    gaps.append(
                        JourneyGap(
                            message=unresolved_msg,
                            source_file=source_file,
                            source_line=line,
                            confidence=Confidence.LOW,
                        )
                    )
                return
            value = resolved

        normalized = normalize_url_path(value) if "${" not in value else value
        edges.append(
            NavEdge(
                from_path=from_path,
                to_path=normalized,
                source_file=source_file,
                source_line=line,
                kind=kind,
                confidence=confidence,
            )
        )

    def resolve_expr(expr: Any) -> list[str]:
        return resolve_href_paths(
            source_bytes,
            expr,
            parsed,
            project_dir,
            source_file,
            aliases=aliases,
        )

    def handle_jsx(node: Any) -> None:
        name = _jsx_name(source_bytes, node)
        if not name:
            return
        line = node.start_point[0] + 1
        if name in link_tags:
            raw = _jsx_attr_string(source_bytes, node, "href")
            if raw is not None:
                emit_path(raw, "link", line, f"dynamic {name} href unresolved")
            else:
                expr = _jsx_attr_expression(source_bytes, node, "href")
                if expr is not None:
                    resolved = resolve_expr(expr)
                    if resolved:
                        for target in resolved:
                            emit_path(target, "link", line, None, gap_on_unresolved=False)
                    else:
                        gaps.append(
                            JourneyGap(
                                message=f"dynamic {name} href unresolved",
                                source_file=source_file,
                                source_line=line,
                                confidence=Confidence.LOW,
                            )
                        )
                elif _jsx_has_attr(source_bytes, node, "href"):
                    gaps.append(
                        JourneyGap(
                            message=f"dynamic {name} href unresolved",
                            source_file=source_file,
                            source_line=line,
                            confidence=Confidence.LOW,
                        )
                    )
            return

        if name == "a":
            raw = _jsx_attr_string(source_bytes, node, "href")
            if raw is not None:
                emit_path(raw, "anchor", line)
            else:
                expr = _jsx_attr_expression(source_bytes, node, "href")
                if expr is not None:
                    for target in resolve_expr(expr):
                        emit_path(target, "anchor", line, gap_on_unresolved=False)
            return

        # Pass-through component props: <NavRow href="/tools/" />.
        if not _jsx_has_attr(source_bytes, node, "href"):
            return
        raw = _jsx_attr_string(source_bytes, node, "href")
        if raw is not None:
            if raw.startswith(("/", "#/")):
                emit_path(raw, "link", line)
            return
        expr = _jsx_attr_expression(source_bytes, node, "href")
        if expr is not None:
            for target in resolve_expr(expr):
                if target.startswith(("/", "#/")):
                    emit_path(target, "link", line, gap_on_unresolved=False)

    def walk(node: Any, in_array: bool = False) -> None:
        if node.type in {"jsx_self_closing_element", "jsx_opening_element"}:
            handle_jsx(node)

        if node.type == "object" and in_array:
            target = _nav_config_target(source_bytes, node)
            if target is not None:
                raw, line = target
                emit_path(raw, "nav_config", line)

        if node.type == "call_expression":
            line = node.start_point[0] + 1
            method = _router_method(source_bytes, node, router_vars)
            if method is not None:
                args = _call_args(node)
                if not args:
                    gaps.append(
                        JourneyGap(
                            message=f"dynamic router.{method} target unresolved",
                            source_file=source_file,
                            source_line=line,
                            confidence=Confidence.LOW,
                        )
                    )
                else:
                    resolved = resolve_expr(args[0])
                    if resolved:
                        for target in resolved:
                            emit_path(
                                target, "navigate", line,
                                f"dynamic router.{method} target unresolved",
                                gap_on_unresolved=False,
                            )
                    else:
                        gaps.append(
                            JourneyGap(
                                message=f"dynamic router.{method} target unresolved",
                                source_file=source_file,
                                source_line=line,
                                confidence=Confidence.LOW,
                            )
                        )
            else:
                callee = node.children[0] if node.children else None
                if callee is not None and callee.type == "identifier":
                    fn_name = node_text(source_bytes, callee)
                    if fn_name in redirect_names:
                        args = _call_args(node)
                        if args:
                            resolved = resolve_expr(args[0])
                            if resolved:
                                for target in resolved:
                                    emit_path(
                                        target, "redirect", line,
                                        f"dynamic {fn_name} target unresolved",
                                        gap_on_unresolved=False,
                                    )
                            else:
                                gaps.append(
                                    JourneyGap(
                                        message=f"dynamic {fn_name} target unresolved",
                                        source_file=source_file,
                                        source_line=line,
                                        confidence=Confidence.LOW,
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


def iter_nav_candidate_files(project_dir: Path) -> list[Path]:
    files: list[Path] = []
    for path in iter_files(project_dir, extra_skip=EXTRA_SKIP):
        if path.suffix not in SOURCE_EXTENSIONS:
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
    """Scan a Next project for static navigation targets."""
    project_dir = project_dir.resolve()
    file_routes = build_file_route_index(routes)
    known_routes = {route.url_path for route in routes}
    base, aliases = load_path_aliases(project_dir)
    edges: list[NavEdge] = []
    gaps: list[JourneyGap] = []
    seen: set[tuple[str | None, str, str, str]] = set()

    for abs_path in iter_nav_candidate_files(project_dir):
        source_file = str(abs_path.relative_to(project_dir)).replace("\\", "/")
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
                    matched = match_next_route(to_path, known_routes)
                    if matched is not None:
                        to_path = matched
                        confidence = Confidence.MEDIUM

            edge = NavEdge(
                from_path=edge.from_path,
                to_path=to_path,
                source_file=edge.source_file,
                source_line=edge.source_line,
                kind=edge.kind,
                confidence=confidence,
            )
            key = (edge.from_path, edge.to_path, edge.kind, edge.source_file)
            if key in seen:
                continue
            seen.add(key)
            edges.append(edge)
            if (
                known_routes
                and edge.to_path not in known_routes
                and edge.to_path != "*"
                and edge.confidence in {Confidence.HIGH, Confidence.MEDIUM}
            ):
                gaps.append(
                    JourneyGap(
                        message=f"nav target not in route tree: {edge.to_path}",
                        source_file=edge.source_file,
                        source_line=edge.source_line,
                        confidence=Confidence.MEDIUM,
                    )
                )

    return edges, gaps


class NextExtractor:
    """Next.js plugin — App/Pages Router filesystem routes + parse_js navigation."""

    framework = "next"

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


# Compatibility aliases for callers that follow the TanStack/Expo helper names.
NextJsExtractor = NextExtractor
file_to_route_url = app_file_to_route_url


def find_app_root(project_dir: Path) -> Path | None:
    """Return the App Router root (``app/`` or ``src/app/``), if present."""
    return find_next_roots(project_dir)["app"]


def extract_filesystem_routes(
    project_dir: Path,
    app_root: Path | None = None,
) -> tuple[list[RouteNode], list[JourneyGap]]:
    """Filesystem routes from App Router (or Pages Router when app is absent)."""
    project_dir = project_dir.resolve()
    if app_root is not None:
        return extract_app_routes(project_dir, app_root)
    roots = find_next_roots(project_dir)
    if roots["app"] is not None:
        return extract_app_routes(project_dir, roots["app"])
    if roots["pages"] is not None:
        return extract_pages_routes(project_dir, roots["pages"])
    return [], [
        JourneyGap(
            message="no Next.js app/ or pages/ directory found",
            confidence=Confidence.LOW,
        )
    ]
