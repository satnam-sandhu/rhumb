"""Deterministic analytics-event extraction and event → route linking (Wave 2).

Rules that matter here:

* A detector fires only when its SDK module is imported in that file. ``--event-call``
  is the explicit exception: the caller names the callee.
* Event names are resolved statically or not at all. Anything the ladder cannot
  prove becomes an :class:`UnresolvedEvent`; it is never reported as a result, and
  a name-less capture never guesses the ``capture`` call itself as a name.
* Linking returns *every* candidate route with the method that produced it. A
  shared layout links to all of its routes; a shared component is never collapsed
  to one route.
* Coverage is part of the answer. Skipped, oversize, unparsable, unassigned, or
  dynamic files mean the name set is incomplete, and callers must not read a miss
  as proof of absence.

This module is envelope-agnostic: it returns absolute project directories and
project-relative POSIX source files, exactly like ``journeys`` plugins. The query
layer maps them with ``query.envelope.project_root_for``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from rhumb.analysis import AnalysisContext
from rhumb.framework import project_root_for_file, resolve_project_dir
from rhumb.journeys.parse_js import (
    ImportBinding,
    JsParseResult,
    extract_import_bindings,
    find_export_specifier_source,
    find_exported_initializer,
    find_local_initializer,
    node_text,
    object_literal_properties,
    parse_js_ts,
    resolve_relative_module,
    same_file_string_constants,
    string_literal_value,
)
from rhumb.journeys.route_files import (
    SOURCE_SUFFIXES,
    is_route_config_file,
    page_file_for_route,
)
from rhumb.journeys.types import Confidence, JourneyGraph

#: Files an event scan can read. ``.vue``/``.svelte`` have no SFC parser yet, so
#: they are counted as unsupported coverage rather than silently ignored.
JS_SUFFIXES = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs")

DEFAULT_MAX_FILE_BYTES = 512 * 1024

#: A barrel re-export may be followed this many hops (docs: "max 2 hops").
MAX_BARREL_HOPS = 2

DYNAMIC_NAME = "dynamic_name"

#: A name proven across files (imported constant, barrel re-export) is inference,
#: not local proof; the link confidence is reported separately.
CROSS_FILE_CONFIDENCE = Confidence.MEDIUM

CALLEE_METHOD = "event_capture"
LINK_METHOD_PAGE_FILE = "page_file"
LINK_METHOD_LAYOUT = "layout"
LINK_METHOD_STEM = "component_stem"


@dataclass(frozen=True)
class EventRecord:
    """One statically resolved event call site."""

    name: str
    callee: str
    detector: str
    source_file: str  # project-relative POSIX
    source_line: int
    project_root: Path  # absolute project directory
    confidence: Confidence = Confidence.HIGH


@dataclass(frozen=True)
class UnresolvedEvent:
    """A capture whose name could not be proven statically."""

    reason: str
    callee: str
    source_file: str
    source_line: int
    project_root: Path


@dataclass(frozen=True)
class EventCoverage:
    """What the scan could and could not see in one project."""

    project_root: Path
    files_scanned: int = 0
    skipped_over_size: int = 0
    skipped_unsupported: int = 0
    parse_failures: int = 0
    dynamic_names: int = 0

    @property
    def complete(self) -> bool:
        return not (
            self.skipped_over_size
            or self.skipped_unsupported
            or self.parse_failures
            or self.dynamic_names
        )

    def reasons(self) -> dict[str, int]:
        counts = {
            "skipped_over_size": self.skipped_over_size,
            "skipped_unsupported": self.skipped_unsupported,
            "parse_failures": self.parse_failures,
            "dynamic_names": self.dynamic_names,
        }
        return {key: value for key, value in counts.items() if value}


@dataclass(frozen=True)
class EventIndex:
    """Every event and unresolved capture in one project."""

    project_root: Path
    records: tuple[EventRecord, ...] = ()
    unresolved: tuple[UnresolvedEvent, ...] = ()
    coverage: EventCoverage = field(default_factory=lambda: EventCoverage(Path(".")))

    def by_name(self, name: str) -> tuple[EventRecord, ...]:
        return tuple(record for record in self.records if record.name == name)

    def names(self) -> tuple[str, ...]:
        return tuple(sorted({record.name for record in self.records}))


@dataclass(frozen=True)
class EventScan:
    """The whole scan across projects, plus files outside every project."""

    indexes: tuple[EventIndex, ...] = ()
    unassigned_files: tuple[str, ...] = ()

    @property
    def complete(self) -> bool:
        return not self.unassigned_files and all(
            index.coverage.complete for index in self.indexes
        )

    def coverage(self) -> tuple[EventCoverage, ...]:
        return tuple(index.coverage for index in self.indexes)


@dataclass(frozen=True)
class LinkedRoute:
    """A route an event is attached to, and why."""

    route: str
    method: str  # page_file | layout | component_stem
    confidence: Confidence


#: ``(absolute project directory, event name)``.
EventKey = tuple[Path, str]


@dataclass(frozen=True)
class _Detector:
    id: str
    module_markers: tuple[str, ...]
    callees: tuple[str, ...]


DETECTORS: tuple[_Detector, ...] = (
    _Detector("posthog", ("posthog",), ("capture",)),
    _Detector("segment", ("segment",), ("track",)),
    _Detector("firebase", ("firebase/analytics",), ("logEvent",)),
)

#: Object-argument keys that hold the event name.
_OBJECT_NAME_KEYS = ("event", "name")


class _ParseCache:
    """Bounded FIFO parse cache; keeps cross-file resolution O(files), not O(hits)."""

    def __init__(self, limit: int = 128) -> None:
        self._items: dict[Path, JsParseResult] = {}
        self._limit = limit

    def get(self, path: Path, source: str | None = None) -> JsParseResult:
        key = Path(path).resolve()
        cached = self._items.get(key)
        if cached is not None:
            return cached
        parsed = parse_js_ts(key, source=source)
        if len(self._items) >= self._limit:
            # Deterministic FIFO eviction: insertion order, not wall-clock order.
            self._items.pop(next(iter(self._items)))
        self._items[key] = parsed
        return parsed


#: Substrings that must appear for a detector to fire. A file without any of
#: them cannot produce an event, so it is read but never parsed.
_DETECTOR_MARKERS: tuple[str, ...] = tuple(
    marker for detector in DETECTORS for marker in detector.module_markers
)


_MODULE_IMPORT = re.compile(
    r"""(?:from\s*|require\s*\(\s*|import\s*\(\s*|import\s+)['"]([^'"]+)['"]"""
)


def _may_contain_event(text: str, custom_calls: Sequence[str]) -> bool:
    """Cheap gate before parsing: the SDK must be *imported*, not merely named.

    A marketing page that links to ``/integrations/posthog/connect`` or says
    "captured yet" cannot produce an event. Parsing those files was the dominant
    cost on a real 450-file app and could turn a prose file into a coverage
    failure.
    """
    for module in _MODULE_IMPORT.findall(text):
        lowered = module.lower()
        if any(marker in lowered for marker in _DETECTOR_MARKERS):
            return True
    lowered = text.lower()
    return any(call.lower() in lowered for call in custom_calls)


@dataclass(frozen=True)
class _Symbol:
    parsed: JsParseResult
    node: Any
    file: str  # project-relative POSIX


def extract_events(
    context: AnalysisContext,
    *,
    event_calls: Sequence[str] = (),
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
) -> EventScan:
    """Scan every scannable file once, assigning events to their deepest project."""
    detections = list(context.projects)
    scan_root = Path(context.project_path)
    cache = _ParseCache()
    custom_calls = tuple(sorted({call.strip() for call in event_calls if call.strip()}))

    records: dict[Path, list[EventRecord]] = {
        detection_dir(scan_root, d): [] for d in detections
    }
    unresolved: dict[Path, list[UnresolvedEvent]] = {root: [] for root in records}
    covered: dict[Path, dict[str, int]] = {
        root: {
            "files_scanned": 0,
            "skipped_over_size": 0,
            "skipped_unsupported": 0,
            "parse_failures": 0,
            "dynamic_names": 0,
        }
        for root in records
    }
    unassigned: list[str] = []

    for raw in context.corpus.get("files", {}).get("code", ()):
        path = Path(raw)
        suffix = path.suffix.lower()
        if suffix == ".json":
            continue

        project_dir = project_root_for_file(scan_root, detections, path)
        if project_dir is None:
            unassigned.append(path.resolve().as_posix())
            continue

        counters = covered[project_dir]
        if suffix not in JS_SUFFIXES:
            counters["skipped_unsupported"] += 1
            continue
        try:
            size = path.stat().st_size
        except OSError:
            counters["parse_failures"] += 1
            continue
        if size > max_file_bytes:
            counters["skipped_over_size"] += 1
            continue

        try:
            data = path.read_bytes()
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            # A non-UTF-8 file can only be an event-coverage gap if it plausibly
            # imports a detector. A prose/asset file with one bad byte is not.
            if not _may_contain_event(
                data.decode("utf-8", errors="replace"), custom_calls
            ):
                continue
            counters["parse_failures"] += 1
            continue
        except OSError:
            counters["parse_failures"] += 1
            continue

        counters["files_scanned"] += 1
        if not _may_contain_event(text, custom_calls):
            # Read but not parsed: no detector module and no custom callee text.
            continue

        parsed = cache.get(path, text)
        if not parsed.ok or parsed.root is None:
            counters["parse_failures"] += 1
            continue

        rel_file = _relative_posix(path, project_dir)
        file_records, file_unresolved = _events_from_file(
            parsed,
            project_dir=project_dir,
            rel_file=rel_file,
            cache=cache,
            custom_calls=custom_calls,
        )
        records[project_dir].extend(file_records)
        unresolved[project_dir].extend(file_unresolved)
        counters["dynamic_names"] += len(file_unresolved)

    indexes = []
    for project_dir in sorted(records, key=lambda path: path.as_posix()):
        project_records = sorted(
            records[project_dir],
            key=lambda record: (record.name, record.source_file, record.source_line),
        )
        project_unresolved = sorted(
            unresolved[project_dir],
            key=lambda item: (item.source_file, item.source_line, item.reason),
        )
        indexes.append(
            EventIndex(
                project_root=project_dir,
                records=tuple(project_records),
                unresolved=tuple(project_unresolved),
                coverage=EventCoverage(project_root=project_dir, **covered[project_dir]),
            )
        )

    return EventScan(indexes=tuple(indexes), unassigned_files=tuple(sorted(unassigned)))


def detection_dir(scan_root: Path, detection: Any) -> Path:
    """Absolute project directory for a framework detection."""
    return resolve_project_dir(Path(scan_root).resolve(), detection.root).resolve()


def _route_file_maps(
    graph: JourneyGraph,
) -> tuple[
    dict[str, list[tuple[str, Confidence]]],
    dict[str, list[str]],
    dict[str, list[str]],
]:
    """Build the shared file → route lookup tables used by every linker."""
    project_dir = Path(graph.project_root)
    page_map: dict[str, list[tuple[str, Confidence]]] = {}
    layout_map: dict[str, list[str]] = {}
    stem_map: dict[str, list[str]] = {}

    for route in graph.routes:
        page_file, page_confidence = page_file_for_route(route, project_dir)
        if page_file:
            page_map.setdefault(page_file, []).append((route.url_path, page_confidence))
        elif route.component and route.component.endswith(SOURCE_SUFFIXES):
            # Declared by the route config but not present on disk (a stale or
            # guessed RR component path). Path equality is still evidence, but it
            # cannot claim high confidence.
            page_map.setdefault(route.component, []).append(
                (route.url_path, Confidence.MEDIUM)
            )

        layout = route.layout
        if layout and layout.endswith(SOURCE_SUFFIXES) and not is_route_config_file(layout):
            layout_map.setdefault(layout, []).append(route.url_path)

        # Only page-like stems participate. A generated route tree or a router
        # config module is a route *definition*, not a page; matching an event in
        # ``routes.ts`` to it by stem is exactly the false link to avoid.
        stem = _stem(page_file)
        if not stem and route.component and "/" not in route.component and not route.component.endswith(
            SOURCE_SUFFIXES
        ):
            stem = _stem(route.component)
        if stem:
            stem_map.setdefault(stem, []).append(route.url_path)

    return page_map, layout_map, stem_map


def _linked_methods(
    source_file: str,
    *,
    page_map: dict[str, list[tuple[str, Confidence]]],
    layout_map: dict[str, list[str]],
    stem_map: dict[str, list[str]],
) -> list[LinkedRoute]:
    methods: list[LinkedRoute] = []
    for route_path, confidence in page_map.get(source_file, ()):
        methods.append(LinkedRoute(route_path, LINK_METHOD_PAGE_FILE, confidence))
    if not methods:
        for route_path in layout_map.get(source_file, ()):
            methods.append(LinkedRoute(route_path, LINK_METHOD_LAYOUT, Confidence.MEDIUM))
    if not methods:
        for route_path in stem_map.get(_stem(source_file) or "", ()):
            methods.append(
                LinkedRoute(route_path, LINK_METHOD_STEM, Confidence.MEDIUM)
            )
    return methods


def link_source_file(graph: JourneyGraph, source_file: str) -> tuple[str, ...]:
    """Routes associated with one project-relative source file, sorted unique.

    Uses the same evidence precedence as :func:`link_events`: page file, then
    layout, then component-stem match. Shared files link to every candidate.
    """
    page_map, layout_map, stem_map = _route_file_maps(graph)
    methods = _linked_methods(
        source_file,
        page_map=page_map,
        layout_map=layout_map,
        stem_map=stem_map,
    )
    return tuple(sorted({method.route for method in methods}))


def link_events(index: EventIndex, graph: JourneyGraph) -> dict[EventKey, tuple[LinkedRoute, ...]]:
    """Attach every event name in ``index`` to the routes that can explain it.

    Methods, in order, all candidates returned:

    ``page_file``       the capture lives in the route's page component file
    ``layout``          the capture lives in a layout file used by those routes
    ``component_stem``  file stems match (``Checkout.tsx`` ↔ ``Checkout``)
    """
    page_map, layout_map, stem_map = _route_file_maps(graph)

    by_name: dict[str, list[LinkedRoute]] = {}
    for record in index.records:
        methods = _linked_methods(
            record.source_file,
            page_map=page_map,
            layout_map=layout_map,
            stem_map=stem_map,
        )
        if not methods:
            continue
        bucket = by_name.setdefault(record.name, [])
        bucket.extend(methods)

    links: dict[EventKey, tuple[LinkedRoute, ...]] = {}
    for name, candidates in by_name.items():
        unique: dict[str, LinkedRoute] = {}
        for candidate in sorted(candidates, key=lambda item: (item.route, item.method)):
            unique.setdefault(candidate.route, candidate)
        links[(index.project_root, name)] = tuple(
            unique[route] for route in sorted(unique)
        )
    return links


# --- per-file extraction -------------------------------------------------


def _events_from_file(
    parsed: JsParseResult,
    *,
    project_dir: Path,
    rel_file: str,
    cache: _ParseCache,
    custom_calls: Sequence[str],
) -> tuple[list[EventRecord], list[UnresolvedEvent]]:
    bindings = extract_import_bindings(parsed)
    local_consts = same_file_string_constants(parsed)
    records: list[EventRecord] = []
    unresolved: list[UnresolvedEvent] = []

    def walk(node: Any) -> None:
        if node.type == "call_expression":
            handled = _handle_call(
                node,
                parsed=parsed,
                bindings=bindings,
                local_consts=local_consts,
                project_dir=project_dir,
                importer=Path(rel_file),
                cache=cache,
                custom_calls=custom_calls,
            )
            if handled is not None:
                name, callee, detector, confidence, reason = handled
                line = node.start_point[0] + 1
                if name is None:
                    unresolved.append(
                        UnresolvedEvent(
                            reason=reason or DYNAMIC_NAME,
                            callee=callee,
                            source_file=rel_file,
                            source_line=line,
                            project_root=project_dir,
                        )
                    )
                else:
                    records.append(
                        EventRecord(
                            name=name,
                            callee=callee,
                            detector=detector,
                            source_file=rel_file,
                            source_line=line,
                            project_root=project_dir,
                            confidence=confidence,
                        )
                    )
        for child in node.children:
            walk(child)

    walk(parsed.root)
    return _dedupe(records), unresolved


def _handle_call(
    call: Any,
    *,
    parsed: JsParseResult,
    bindings: Mapping[str, ImportBinding],
    local_consts: Mapping[str, str],
    project_dir: Path,
    importer: Path,
    cache: _ParseCache,
    custom_calls: Sequence[str],
) -> tuple[str | None, str, str, Confidence, str | None] | None:
    """Return ``(name, callee, detector, confidence, reason)`` or ``None``."""
    source_bytes = parsed.source_bytes
    if not call.children:
        return None
    function = call.children[0]
    callee = node_text(source_bytes, function)
    arguments = next((child for child in call.children if child.type == "arguments"), None)
    args = [child for child in arguments.children if child.type not in {"(", ")", ","}] if arguments else []

    object_name, property_name = _member_parts(source_bytes, function)
    matched = _match_detector(
        object_name=object_name,
        property_name=property_name,
        bare_name=node_text(source_bytes, function) if object_name is None else None,
        bindings=bindings,
        callee=callee,
        custom_calls=custom_calls,
    )
    if matched is None:
        return None
    detector, detector_confidence = matched

    index = 0
    if detector == "firebase" and args and not _is_string_node(args[0]):
        index = 1
    if index >= len(args):
        return None, callee, detector, detector_confidence, DYNAMIC_NAME

    name_node = _name_node(source_bytes, args[index])
    if name_node is None:
        return None, callee, detector, detector_confidence, DYNAMIC_NAME

    name, name_confidence, reason = _resolve_string(
        name_node,
        parsed=parsed,
        bindings=bindings,
        local_consts=local_consts,
        project_dir=project_dir,
        importer=importer,
        cache=cache,
        depth=0,
    )
    if name is None:
        return None, callee, detector, detector_confidence, reason
    return name, callee, detector, _weakest(name_confidence, detector_confidence), None


def _match_detector(
    *,
    object_name: str | None,
    property_name: str | None,
    bare_name: str | None,
    bindings: Mapping[str, ImportBinding],
    callee: str,
    custom_calls: Sequence[str],
) -> tuple[str, Confidence] | None:
    if callee in custom_calls:
        return "custom", Confidence.HIGH

    if object_name and property_name:
        binding = bindings.get(object_name)
        if binding is None:
            return None
        for detector in DETECTORS:
            if not any(marker in binding.module for marker in detector.module_markers):
                continue
            if binding.kind in {"default", "namespace"} and property_name in detector.callees:
                return detector.id, Confidence.HIGH
        return None

    if bare_name:
        binding = bindings.get(bare_name)
        if binding is None or binding.kind != "named":
            return None
        for detector in DETECTORS:
            if not any(marker in binding.module for marker in detector.module_markers):
                continue
            if binding.imported in detector.callees:
                # ``import { track }`` is the canonical shape; a renamed local
                # (``import { track as t }``) is still provable but one step less
                # certain, so it reports medium.
                confidence = (
                    Confidence.HIGH if bare_name == binding.imported else Confidence.MEDIUM
                )
                return detector.id, confidence
    return None


def _name_node(source_bytes: bytes, node: Any) -> Any | None:
    """Unwrap the object-argument form ``{event: ...}`` / ``{name: ...}``."""
    if node.type != "object":
        return node
    for child in node.children:
        if child.type != "pair":
            continue
        key = None
        value = None
        for part in child.children:
            if part.type in {"property_identifier", "string", "identifier"} and key is None:
                key = string_literal_value(source_bytes, part) or node_text(source_bytes, part)
            elif key is not None and value is None and part.type != ":":
                value = part
        if key in _OBJECT_NAME_KEYS and value is not None:
            return value
    return None


def _resolve_string(
    node: Any,
    *,
    parsed: JsParseResult,
    bindings: Mapping[str, ImportBinding],
    local_consts: Mapping[str, str],
    project_dir: Path,
    importer: Path,
    cache: _ParseCache,
    depth: int,
) -> tuple[str | None, Confidence, str | None]:
    """The name ladder. First provable rung wins; otherwise ``dynamic_name``."""
    literal = string_literal_value(parsed.source_bytes, node)
    if literal is not None:
        return literal, Confidence.HIGH, None

    if node.type == "identifier":
        name = node_text(parsed.source_bytes, node)
        if name in local_consts:
            return local_consts[name], Confidence.HIGH, None
        binding = bindings.get(name)
        if binding is None:
            return None, Confidence.LOW, DYNAMIC_NAME
        symbol = _follow_symbol(project_dir, importer, binding, cache, depth=0)
        if symbol is None:
            return None, Confidence.LOW, DYNAMIC_NAME
        return _resolve_node_in_symbol(symbol, project_dir, cache)

    if node.type == "member_expression":
        object_name, property_name = _member_parts(parsed.source_bytes, node)
        if object_name and property_name:
            init = find_local_initializer(parsed, object_name)
            if init is not None:
                value = object_literal_properties(parsed, init).get(property_name)
                if value is not None:
                    return value, Confidence.HIGH, None
            binding = bindings.get(object_name)
            if binding is not None:
                symbol = _follow_symbol(project_dir, importer, binding, cache, depth=0)
                if symbol is not None:
                    value = object_literal_properties(symbol.parsed, symbol.node).get(
                        property_name
                    )
                    if value is not None:
                        return value, CROSS_FILE_CONFIDENCE, None
        return None, Confidence.LOW, DYNAMIC_NAME

    return None, Confidence.LOW, DYNAMIC_NAME


def _resolve_node_in_symbol(
    symbol: _Symbol, project_dir: Path, cache: _ParseCache
) -> tuple[str | None, Confidence, str | None]:
    """Resolve a symbol that ended up at an exported initializer node."""
    literal = string_literal_value(symbol.parsed.source_bytes, symbol.node)
    if literal is not None:
        return literal, CROSS_FILE_CONFIDENCE, None

    if symbol.node.type == "identifier":
        inner = node_text(symbol.parsed.source_bytes, symbol.node)
        local = same_file_string_constants(symbol.parsed).get(inner)
        if local is not None:
            return local, CROSS_FILE_CONFIDENCE, None
        binding = extract_import_bindings(symbol.parsed).get(inner)
        if binding is not None:
            nested = _follow_symbol(
                project_dir, Path(symbol.file), binding, cache, depth=1
            )
            if nested is not None:
                return _resolve_node_in_symbol(nested, project_dir, cache)
    return None, Confidence.LOW, DYNAMIC_NAME


def _follow_symbol(
    project_dir: Path,
    importer: Path,
    binding: ImportBinding,
    cache: _ParseCache,
    *,
    depth: int,
) -> _Symbol | None:
    """Resolve ``import {X} from "./m"`` (and barrels ≤ 2 hops) to its initializer."""
    if depth > MAX_BARREL_HOPS:
        return None
    if binding.imported == "*":
        return None
    target = resolve_relative_module(project_dir, importer, binding.module)
    if target is None:
        return None
    parsed = cache.get(Path(project_dir) / target)
    if not parsed.ok or parsed.root is None:
        return None

    init = find_exported_initializer(parsed, binding.imported)
    if init is not None:
        confidence_file = target
        return _Symbol(parsed=parsed, node=init, file=confidence_file)

    specifier = find_export_specifier_source(parsed, binding.imported)
    if specifier is None:
        return None
    imported = binding.imported if specifier.imported == "*" else specifier.imported
    return _follow_symbol(
        project_dir,
        Path(target),
        ImportBinding(module=specifier.module, imported=imported, kind="named"),
        cache,
        depth=depth + 1,
    )


def _is_string_node(node: Any) -> bool:
    return node.type in {"string", "template_string"}


def _member_parts(source_bytes: bytes, node: Any) -> tuple[str | None, str | None]:
    if node.type != "member_expression":
        return None, None
    object_name = None
    property_name = None
    for child in node.children:
        if child.type == "identifier" and object_name is None:
            object_name = node_text(source_bytes, child)
        elif child.type == "property_identifier" and object_name is not None:
            property_name = node_text(source_bytes, child)
    return object_name, property_name


def _dedupe(records: Iterable[EventRecord]) -> list[EventRecord]:
    seen: set[tuple[Any, ...]] = set()
    unique: list[EventRecord] = []
    for record in records:
        key = (record.name, record.source_file, record.source_line)
        if key in seen:
            continue
        seen.add(key)
        unique.append(record)
    return unique


def _relative_posix(path: Path, project_dir: Path) -> str:
    try:
        return path.resolve().relative_to(project_dir.resolve()).as_posix()
    except ValueError:
        return path.name


def _stem(path: str | None) -> str | None:
    if not path:
        return None
    return Path(path).stem


def _weakest(*confidence: Confidence) -> Confidence:
    order = {Confidence.LOW: 0, Confidence.MEDIUM: 1, Confidence.HIGH: 2}
    return min(confidence, key=lambda value: order[value])
