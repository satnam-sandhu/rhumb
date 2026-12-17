"""SvelteKit journey plugin — filesystem routes + Svelte template/script nav.

Route table:
- ``src/routes`` (or ``routes`` / ``svelte.config`` override)
- ``+page.svelte`` / ``+page.ts`` leaves; ``+layout.svelte`` chains
- route groups ``(group)`` omitted; dynamic ``[id]``, rest ``[...rest]`` and
  optional rest ``[[...rest]]`` kept in SvelteKit form
- ``+server``, ``+error``, ``+loading`` and non-route component files ignored

Navigation:
- Svelte markup ``<a href>`` (static or bound), form actions and component href
- ``goto(...)`` from ``$app/navigation``; ``redirect(...)`` from ``@sveltejs/kit``
- Svelte ``<script>`` blocks (TS/JS) parsed through the shared ``parse_js`` shell

Dynamic targets soften against the route table; misses become explicit gaps.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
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
MODULE_EXTENSIONS = (".tsx", ".ts", ".jsx", ".js", ".mjs", ".cjs")
NAV_SCAN_MARKERS = ("goto(", "redirect(", "href=", "action=")
ROUTE_ROOTS = ("src/routes", "routes")
ROUTE_CONFIG_RE = re.compile(
    r"""files\s*:\s*\{[^}]*routes\s*:\s*['"]([^'"]+)['"]""", re.S
)
_PAGE_FILE_RE = re.compile(r"^\+page(?:@[^.]*)?\.(svelte|tsx|ts|jsx|js)$")
_LAYOUT_FILE_RE = re.compile(r"^\+layout(?:@[^.]*)?\.(svelte|tsx|ts|jsx|js)$")
_SCRIPT_RE = re.compile(r"<script\b(?P<attrs>[^>]*)>(?P<body>.*?)</script>", re.S | re.I)
_STYLE_RE = re.compile(r"<style\b[^>]*>.*?</style>", re.S | re.I)
_COMMENT_RE = re.compile(r"<!--.*?-->", re.S)
_TAG_RE = re.compile(
    r"""<(?P<tag>[A-Za-z][\w:.-]*)(?P<attrs>(?:"[^"]*"|'[^']*'|\{[^{}]*\}|[^>"'{])*)>""",
    re.S,
)
_TEMPLATE_INTERP_RE = re.compile(r"\$\{[^}]+\}")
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
# Route discovery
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
    """Locate the SvelteKit routes directory (config override, then defaults)."""
    project_dir = project_dir.resolve()
    for config_name in ("svelte.config.js", "svelte.config.ts"):
        config = project_dir / config_name
        if config.is_file():
            try:
                text = config.read_text(encoding="utf-8")
            except OSError:
                text = ""
            match = ROUTE_CONFIG_RE.search(text)
            if match:
                candidate = (project_dir / match.group(1)).resolve()
                if candidate.is_dir():
                    return candidate
    for rel in ROUTE_ROOTS:
        candidate = project_dir / rel
        if candidate.is_dir():
            return candidate.resolve()
    return None


def _is_group_segment(name: str) -> bool:
    return len(name) >= 2 and name.startswith("(") and name.endswith(")")


def _is_rest_segment(name: str) -> bool:
    return name.startswith("[...") or name.startswith("[[...")


def _is_dynamic_segment(name: str) -> bool:
    return name.startswith("[") and name.endswith("]")


def file_to_route_url(rel: Path) -> tuple[str, bool, bool] | None:
    """Map a page file path relative to routes root → URL info."""
    if not _PAGE_FILE_RE.match(rel.name):
        return None
    segments: list[str] = []
    for part in rel.parent.parts:
        if not part or part == ".":
            continue
        if _is_group_segment(part):
            continue
        segments.append(part)
    if not segments:
        return ("/", True, False)
    url = "/" + "/".join(segments)
    is_wildcard = any(_is_rest_segment(part) for part in segments)
    return (url, False, is_wildcard)


def _pick_page_file(files: list[Path]) -> Path | None:
    if not files:
        return None

    def score(path: Path) -> tuple[int, str]:
        name = path.name
        if name.endswith(".svelte"):
            return (0, name)
        if name.endswith(".tsx"):
            return (1, name)
        if name.endswith(".ts"):
            return (2, name)
        return (3, name)

    return sorted(files, key=score)[0]


def collect_layouts(routes_root: Path, page_file: Path, project_dir: Path) -> list[str]:
    """Nearest-first ``+layout.*`` chain from page dir up to routes root."""
    layouts: list[str] = []
    current = page_file.parent.resolve()
    root = routes_root.resolve()
    while True:
        candidates = [
            p
            for p in sorted(current.iterdir())
            if _LAYOUT_FILE_RE.match(p.name) and p.is_file()
        ] if current.is_dir() else []
        if candidates:
            def score(path: Path) -> tuple[int, str]:
                if path.name.endswith(".svelte"):
                    return (0, path.name)
                return (1, path.name)
            chosen = sorted(candidates, key=score)[0]
            layouts.append(str(chosen.relative_to(project_dir)).replace("\\", "/"))
        if current == root or current.parent == current:
            break
        current = current.parent
    return layouts


def _confidence_for_url(url: str) -> Confidence:
    if "[" in url:
        return Confidence.MEDIUM
    return Confidence.HIGH


def extract_filesystem_routes(
    project_dir: Path,
    routes_dir: Path | None = None,
) -> tuple[list[RouteNode], list[JourneyGap]]:
    project_dir = project_dir.resolve()
    root = (routes_dir or find_routes_dir(project_dir))
    routes: list[RouteNode] = []
    gaps: list[JourneyGap] = []
    if root is None:
        gaps.append(
            JourneyGap(
                message="no SvelteKit src/routes directory found",
                confidence=Confidence.LOW,
            )
        )
        return routes, gaps
    root = root.resolve()
    pages_by_dir: dict[Path, list[Path]] = {}
    for path in iter_files(root):
        if _PAGE_FILE_RE.match(path.name):
            pages_by_dir.setdefault(path.parent, []).append(path)

    seen_urls: dict[str, str] = {}
    for directory in sorted(pages_by_dir):
        chosen = _pick_page_file(pages_by_dir[directory])
        if chosen is None:
            continue
        rel = chosen.relative_to(root)
        mapped = file_to_route_url(rel)
        if mapped is None:
            continue
        url_path, is_index, is_wildcard = mapped
        source_file = str(chosen.relative_to(project_dir)).replace("\\", "/")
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
        layouts = collect_layouts(root, chosen, project_dir)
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
    meta = {
        "route_source": "filesystem",
        "dynamic_form": "sveltekit",
        "routes_dir": (
            str(root.relative_to(project_dir)).replace("\\", "/") if root else ""
        ),
    }
    return routes, gaps, meta


# ---------------------------------------------------------------------------
# Dynamic matching
# ---------------------------------------------------------------------------


def _dynamic_segment_regex(part: str) -> str:
    if part.startswith("[[..."):
        return r"(?:/.*)?"
    if part.startswith("[..."):
        return r"/.+"
    if _is_dynamic_segment(part):
        return r"/[^/]+"
    return "/" + re.escape(part)


def _route_regex(route: str) -> re.Pattern[str]:
    parts = [p for p in route.strip("/").split("/") if p]
    body = "".join(_dynamic_segment_regex(p) for p in parts)
    return re.compile("^" + body + "/?$")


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
            if _is_rest_segment(rp):
                if ri != len(route_parts) - 1:
                    matched = False
                    break
                if rp.startswith("[[..."):
                    pass
                elif not target_parts[i:]:
                    matched = False
                    break
                i = len(target_parts)
                break
            if i >= len(target_parts):
                matched = False
                break
            tp = target_parts[i]
            if _is_dynamic_segment(rp):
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
    matches = [
        r for r in known_routes if r != "*" and _route_regex(r).match(path)
    ]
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
    project_dir = project_dir.resolve()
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
    fallback_root = project_dir / "src" if (project_dir / "src").is_dir() else project_dir
    return project_dir, [("$lib/*", [str(fallback_root.relative_to(project_dir) / "*")])]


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
        for key in ("href", "path", "to", "pathname"):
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
# Svelte markup / script nav
# ---------------------------------------------------------------------------


def _mask_spans(text: str, spans: list[tuple[int, int]]) -> str:
    chars = list(text)
    for start, end in spans:
        for i in range(start, end):
            if chars[i] != "\n":
                chars[i] = " "
    return "".join(chars)


def extract_script_blocks(text: str) -> list[tuple[str, str, int]]:
    blocks: list[tuple[str, str, int]] = []
    for match in _SCRIPT_RE.finditer(text):
        attrs = match.group("attrs") or ""
        body = match.group("body") or ""
        line_offset = text[: match.start("body")].count("\n")
        blocks.append((attrs, body, line_offset))
    return blocks


def _parse_tag_attrs(attr_text: str) -> list[tuple[str, str | None, bool]]:
    attrs: list[tuple[str, str | None, bool]] = []
    i = 0
    n = len(attr_text)
    while i < n:
        while i < n and attr_text[i].isspace():
            i += 1
        if i >= n:
            break
        if attr_text[i] in {"/", ">"}:
            i += 1
            continue
        start = i
        while i < n and not attr_text[i].isspace() and attr_text[i] not in {"=", ">", "/"}:
            i += 1
        name = attr_text[start:i]
        while i < n and attr_text[i].isspace():
            i += 1
        if i >= n or attr_text[i] != "=":
            if name:
                attrs.append((name, None, False))
            continue
        i += 1
        while i < n and attr_text[i].isspace():
            i += 1
        if i >= n:
            break
        ch = attr_text[i]
        if ch in {'"', "'"}:
            quote = ch
            i += 1
            vstart = i
            while i < n and attr_text[i] != quote:
                i += 1
            value = attr_text[vstart:i]
            if i < n:
                i += 1
            attrs.append((name, value, False))
        elif ch == "{":
            depth = 1
            i += 1
            vstart = i
            while i < n and depth > 0:
                if attr_text[i] == "{":
                    depth += 1
                elif attr_text[i] == "}":
                    depth -= 1
                    if depth == 0:
                        break
                i += 1
            value = attr_text[vstart:i]
            if i < n:
                i += 1
            attrs.append((name, value, True))
        else:
            vstart = i
            while i < n and not attr_text[i].isspace() and attr_text[i] not in {">"}:
                i += 1
            attrs.append((name, attr_text[vstart:i], False))
    return attrs


def _parse_expression_node(expr: str) -> tuple[JsParseResult, Any] | None:
    script = f"const __sk_target = {expr};"
    parsed = parse_js_ts(Path("__sk_expr__.ts"), source=script)
    if not parsed.ok or parsed.root is None:
        return None
    node = find_local_initializer(parsed, "__sk_target")
    if node is None:
        return None
    return parsed, node


def extract_markup_navigation(
    markup: str,
    full_text: str,
    markup_offset: int,
    source_file: str,
    from_path: str | None,
    *,
    project_dir: Path | None = None,
    aliases: list[tuple[str, list[str]]] | None = None,
) -> tuple[list[NavEdge], list[JourneyGap]]:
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

    for match in _TAG_RE.finditer(markup):
        tag = match.group("tag")
        tag_lower = tag.lower()
        if tag_lower in {"script", "style"}:
            continue
        attrs = _parse_tag_attrs(match.group("attrs") or "")
        attr_map = {name.lower(): (value, bound) for name, value, bound in attrs}
        line = full_text[: markup_offset + match.start()].count("\n") + 1

        if tag_lower == "a" and "href" in attr_map:
            value, bound = attr_map["href"]
            if value is None:
                continue
            if not bound:
                emit(value, "anchor", line)
            else:
                parsed_expr = _parse_expression_node(value)
                if parsed_expr is not None:
                    parsed, node = parsed_expr
                    for target in resolve_nav_targets(
                        parsed.source_bytes, node, parsed, project_dir, source_file,
                        aliases=aliases,
                    ):
                        emit(target, "anchor", line, gap=False)
            continue

        if tag_lower == "form" and "action" in attr_map:
            value, bound = attr_map["action"]
            if value is None:
                continue
            if not bound:
                emit(value, "navigate", line)
            else:
                parsed_expr = _parse_expression_node(value)
                if parsed_expr is not None:
                    parsed, node = parsed_expr
                    for target in resolve_nav_targets(
                        parsed.source_bytes, node, parsed, project_dir, source_file,
                        aliases=aliases,
                    ):
                        emit(target, "navigate", line, gap=False)
            continue

        # Pass-through component prop: <Button href="/x" />.
        if "href" in attr_map:
            value, bound = attr_map["href"]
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
                        parsed.source_bytes, node, parsed, project_dir, source_file,
                        aliases=aliases,
                    ):
                        if target.startswith("/"):
                            emit(target, "link", line, gap=False)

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
    if not parsed.ok or parsed.root is None:
        return [], []
    source_bytes = parsed.source_bytes
    bindings = extract_import_bindings(parsed)
    goto_names = {"goto"}
    redirect_names = {"redirect"}
    for local, binding in bindings.items():
        if binding.module in {"$app/navigation", "$app/navigation.js"} and binding.imported == "goto":
            goto_names.add(local)
        if binding.module in {"@sveltejs/kit"} and binding.imported == "redirect":
            redirect_names.add(local)
    edges: list[NavEdge] = []
    gaps: list[JourneyGap] = []

    def emit(raw_targets: list[str], kind: str, line: int, msg: str) -> None:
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
            if not value or value.lower().startswith(
                ("http://", "https://", "mailto:", "tel:", "javascript:", "data:", "//")
            ):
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
                    kind=kind,
                    confidence=Confidence.HIGH,
                )
            )

    def call_args(call: Any) -> list[Any]:
        args = next((c for c in call.children if c.type == "arguments"), None)
        if args is None:
            return []
        return [c for c in args.children if c.type not in {"(", ")", ","}]

    def walk(node: Any) -> None:
        if node.type == "call_expression" and node.children:
            callee = node.children[0]
            if callee.type == "identifier":
                name = node_text(source_bytes, callee)
                line = node.start_point[0] + 1
                args = call_args(node)
                if name in goto_names:
                    targets = (
                        resolve_nav_targets(
                            source_bytes, args[0], parsed, project_dir, source_file,
                            aliases=aliases,
                        )
                        if args
                        else []
                    )
                    emit(targets, "navigate", line, "dynamic goto target unresolved")
                elif name in redirect_names:
                    target_arg = None
                    if args:
                        first_text = node_text(source_bytes, args[0]).strip()
                        if re.fullmatch(r"\d{3}", first_text):
                            target_arg = args[1] if len(args) > 1 else None
                        else:
                            target_arg = args[0]
                    targets = (
                        resolve_nav_targets(
                            source_bytes, target_arg, parsed, project_dir, source_file,
                            aliases=aliases,
                        )
                        if target_arg is not None
                        else []
                    )
                    emit(targets, "redirect", line, "dynamic redirect target unresolved")
        for child in node.children:
            walk(child)

    walk(parsed.root)
    return edges, gaps


def _script_suffix(attrs: str) -> str:
    lowered = attrs.lower()
    if "lang=\"ts\"" in lowered or "lang='ts'" in lowered or "lang=ts" in lowered:
        return ".ts"
    if "lang=\"tsx\"" in lowered or "lang='tsx'" in lowered:
        return ".tsx"
    return ".js"


def _augment_file_routes(
    routes: list[RouteNode] | tuple[RouteNode, ...],
) -> dict[str, list[str]]:
    index = build_file_route_index(routes)
    for route in routes:
        if not route.component:
            continue
        comp = Path(route.component)
        directory = comp.parent
        for candidate in (
            "+page.svelte",
            "+page.ts",
            "+page.js",
            "+page.tsx",
            "+page.jsx",
            "+page.server.ts",
            "+page.server.js",
            "+page@.svelte",
        ):
            rel = (directory / candidate).as_posix()
            index.setdefault(rel, []).append(route.url_path)
    return index


def extract_navigation(
    project_dir: Path,
    routes: list[RouteNode] | tuple[RouteNode, ...],
) -> tuple[list[NavEdge], list[JourneyGap]]:
    project_dir = project_dir.resolve()
    file_routes = _augment_file_routes(routes)
    known_routes = {route.url_path for route in routes}
    _base, aliases = load_path_aliases(project_dir)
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
        if suffix not in set(SOURCE_EXTENSIONS) | {".svelte"}:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if not any(marker in text for marker in NAV_SCAN_MARKERS):
            continue
        source_file = _rel_posix(path, project_dir)
        from_path = from_path_for_file(source_file, file_routes)

        if suffix == ".svelte":
            spans = [
                (m.start(), m.end()) for m in _SCRIPT_RE.finditer(text)
            ] + [(m.start(), m.end()) for m in _STYLE_RE.finditer(text)]
            spans += [(m.start(), m.end()) for m in _COMMENT_RE.finditer(text)]
            markup = _mask_spans(text, spans)
            m_edges, m_gaps = extract_markup_navigation(
                markup,
                text,
                0,
                source_file,
                from_path,
                project_dir=project_dir,
                aliases=aliases,
            )
            add_edges(m_edges, m_gaps)

            for attrs, body, line_offset in extract_script_blocks(text):
                synthetic = Path(f"__sk_script__{_script_suffix(attrs)}")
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
        )
        add_edges(n_edges, n_gaps)

    return edges, gaps


class SvelteKitExtractor:
    """SvelteKit plugin — filesystem routes + Svelte markup/script navigation."""

    framework = "sveltekit"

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
