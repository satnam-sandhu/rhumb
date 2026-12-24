"""Heuristic handler-candidate extraction for the agent bundle.

Handlers are *candidates*, not proofs: JSX press/click/submit props, effect
hooks, and Next.js route-handler exports. Navigation candidates come from the
journey graph's nav edges inside the bundle layer. Precision matters more than
recall here, so unresolved or anonymous handlers keep a null symbol.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from rhumb.analysis import AnalysisContext
from rhumb.events import DEFAULT_MAX_FILE_BYTES, JS_SUFFIXES, _ParseCache
from rhumb.framework import project_root_for_file
from rhumb.journeys.parse_js import node_text, parse_js_ts

_ATTRIBUTE_KINDS = (
    ("onPress", "press"),
    ("onLongPress", "press"),
    ("onClick", "click"),
    ("onSubmit", "submit"),
)
_HTTP_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"})
_ROUTE_FILE_STEMS = frozenset({"route"})


@dataclass(frozen=True)
class HandlerCandidate:
    source_file: str  # project-relative POSIX
    source_line: int
    symbol: str | None
    handler_kind: str
    project_root: Path  # absolute project directory


@dataclass(frozen=True)
class _SymbolSpan:
    name: str
    start_line: int
    end_line: int
    declaration_line: int


class SymbolIndex:
    """Lazy per-file symbols and their line spans (1-based, inclusive)."""

    def __init__(self, project_dir: Path, parsed_cache: _ParseCache | None = None) -> None:
        self.project_dir = project_dir.resolve()
        self._cache = parsed_cache or _ParseCache()
        self._spans: dict[Path, list[_SymbolSpan]] = {}

    def _file_spans(self, path: Path) -> list[_SymbolSpan]:
        resolved = path.resolve()
        if resolved in self._spans:
            return self._spans[resolved]
        parsed = self._cache.get(resolved)
        spans: list[_SymbolSpan] = []
        if parsed.ok and parsed.root is not None:
            source_bytes = parsed.source_bytes

            def add(name: str | None, node: Any) -> None:
                if not name:
                    return
                start = node.start_point[0] + 1
                end = node.end_point[0] + 1
                spans.append(_SymbolSpan(name, start, max(start, end), start))

            def walk(node: Any) -> None:
                if node.type in {"function_declaration", "class_declaration"}:
                    name_node = node.child_by_field_name("name")
                    if name_node is not None:
                        add(node_text(source_bytes, name_node), node)
                elif node.type == "method_definition":
                    for child in node.children:
                        if child.type in {"property_identifier", "identifier"}:
                            add(node_text(source_bytes, child), node)
                            break
                elif node.type == "variable_declarator":
                    name_node = node.child_by_field_name("name")
                    if name_node is not None and name_node.type == "identifier":
                        add(node_text(source_bytes, name_node), node)
                for child in node.children:
                    walk(child)

            walk(parsed.root)
        self._spans[resolved] = spans
        return spans

    def symbol_at(self, path: Path, line: int) -> str | None:
        containing = [
            span for span in self._file_spans(path) if span.start_line <= line <= span.end_line
        ]
        if not containing:
            return None
        containing.sort(key=lambda span: (span.end_line - span.start_line, span.start_line))
        return containing[0].name

    def declaration_line(self, path: Path, name: str) -> int | None:
        matching = [span for span in self._file_spans(path) if span.name == name]
        if not matching:
            return None
        return min(span.declaration_line for span in matching)


def _attr_name(source_bytes: bytes, node: Any) -> str | None:
    for child in node.children:
        if child.type in {"identifier", "property_identifier"}:
            return node_text(source_bytes, child)
    return None


def _attr_value_node(node: Any) -> Any | None:
    value = None
    for child in node.children:
        if child.type == "jsx_expression":
            for inner in child.children:
                if inner.type not in {"{", "}"}:
                    value = inner
                    break
    return value


def _attr_symbol(source_bytes: bytes, value: Any | None) -> str | None:
    if value is None:
        return None
    if value.type == "identifier":
        return node_text(source_bytes, value)
    if value.type == "member_expression":
        parts = [
            node_text(source_bytes, child)
            for child in value.children
            if child.type == "property_identifier"
        ]
        return parts[-1] if parts else None
    if value.type == "jsx_expression":
        inner = _attr_value_node(value)
        return _attr_symbol(source_bytes, inner)
    return None


def _call_name(source_bytes: bytes, call: Any) -> str:
    if not call.children:
        return ""
    function = call.children[0]
    text = node_text(source_bytes, function)
    return text.rsplit(".", 1)[-1]


def extract_handlers(
    context: AnalysisContext,
    *,
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
) -> tuple[HandlerCandidate, ...]:
    """Scan JS/TS files for conservative handler candidates."""
    detections = list(context.projects)
    scan_root = Path(context.project_path)
    cache = _ParseCache()
    results: list[HandlerCandidate] = []

    for raw in context.corpus.get("files", {}).get("code", ()):
        path = Path(raw)
        if path.suffix.lower() not in JS_SUFFIXES:
            continue
        project_dir = project_root_for_file(scan_root, detections, path)
        if project_dir is None:
            continue
        try:
            if path.stat().st_size > max_file_bytes:
                continue
            text = path.read_bytes().decode("utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        parsed = cache.get(path, text)
        if not parsed.ok or parsed.root is None:
            continue
        try:
            rel_file = path.resolve().relative_to(project_dir.resolve()).as_posix()
        except ValueError:
            continue
        symbols = SymbolIndex(project_dir, cache)
        source_bytes = parsed.source_bytes
        found: set[tuple[str, int, str | None, str]] = set()

        def add(line: int, symbol: str | None, kind: str) -> None:
            key = (rel_file, line, symbol, kind)
            if key not in found:
                found.add(key)
                results.append(
                    HandlerCandidate(
                        source_file=rel_file,
                        source_line=line,
                        symbol=symbol,
                        handler_kind=kind,
                        project_root=project_dir,
                    )
                )

        is_route_file = path.stem in _ROUTE_FILE_STEMS

        def walk(node: Any) -> None:
            if node.type == "jsx_attribute":
                name = _attr_name(source_bytes, node)
                kind = next(
                    (kind for prop, kind in _ATTRIBUTE_KINDS if name == prop), None
                )
                if kind is not None:
                    value = _attr_value_node(node)
                    symbol = _attr_symbol(source_bytes, value)
                    line = node.start_point[0] + 1
                    if symbol is not None:
                        declared = symbols.declaration_line(path, symbol)
                        if declared is not None:
                            line = declared
                    add(line, symbol, kind)
            elif node.type == "call_expression":
                call = _call_name(source_bytes, node)
                if call == "useEffect":
                    line = node.start_point[0] + 1
                    add(line, symbols.symbol_at(path, line), "effect")
            elif is_route_file and node.type == "export_statement":
                declaration = node.child_by_field_name("declaration")
                candidates: list[tuple[int, str]] = []
                if declaration is not None:
                    if declaration.type == "function_declaration":
                        name_node = declaration.child_by_field_name("name")
                        if name_node is not None:
                            candidates.append(
                                (declaration.start_point[0] + 1, node_text(source_bytes, name_node))
                            )
                    elif declaration.type in {
                        "lexical_declaration",
                        "variable_declaration",
                    }:
                        for child in declaration.children:
                            if child.type == "variable_declarator":
                                name_node = child.child_by_field_name("name")
                                if name_node is not None:
                                    candidates.append(
                                        (child.start_point[0] + 1, node_text(source_bytes, name_node))
                                    )
                for line, name in candidates:
                    if name in _HTTP_METHODS:
                        add(line, name, "route_handler")
            for child in node.children:
                walk(child)

        walk(parsed.root)

    results.sort(
        key=lambda item: (
            item.project_root.as_posix(),
            item.source_file,
            item.source_line,
            item.handler_kind,
            item.symbol or "",
        )
    )
    return tuple(results)
