"""Static feature-flag call detection for the agent bundle.

Like :mod:`rhumb.events`, a detector only fires when its SDK module is imported
in the file. Flag names are resolved from string/template literals or same-file
constants; anything unresolved becomes an explicit unresolved record (the bundle
emits a ``gap``) rather than a guessed flag name.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from rhumb.analysis import AnalysisContext
from rhumb.events import DEFAULT_MAX_FILE_BYTES, JS_SUFFIXES, _ParseCache
from rhumb.framework import project_root_for_file
from rhumb.journeys.parse_js import (
    ImportBinding,
    extract_import_bindings,
    node_text,
    parse_js_ts,
    same_file_string_constants,
    string_literal_value,
)


@dataclass(frozen=True)
class FlagRecord:
    flag: str
    call: str
    source_file: str  # project-relative POSIX
    source_line: int
    project_root: Path  # absolute project directory


@dataclass(frozen=True)
class UnresolvedFlag:
    call: str
    source_file: str
    source_line: int
    project_root: Path


@dataclass(frozen=True)
class FlagIndex:
    project_root: Path
    records: tuple[FlagRecord, ...] = ()
    unresolved: tuple[UnresolvedFlag, ...] = ()


@dataclass(frozen=True)
class _FlagDetector:
    id: str
    markers: tuple[str, ...]
    callees: tuple[str, ...]


DETECTORS: tuple[_FlagDetector, ...] = (
    _FlagDetector(
        "posthog",
        ("posthog-js", "posthog-node", "posthog"),
        ("getFeatureFlag", "isFeatureEnabled", "getFeatureFlagPayload"),
    ),
    _FlagDetector(
        "launchdarkly",
        ("launchdarkly",),
        ("variation", "boolVariation", "stringVariation", "numberVariation"),
    ),
    _FlagDetector(
        "unleash",
        ("unleash-proxy-client", "unleash-client", "unleash"),
        ("isEnabled", "getVariant"),
    ),
    _FlagDetector(
        "statsig",
        ("statsig-js", "statsig-react", "@statsig/"),
        ("checkGate", "useGate", "getConfig"),
    ),
    _FlagDetector(
        "openfeature",
        ("@openfeature/",),
        (
            "getBooleanValue",
            "getStringValue",
            "getNumberValue",
            "getObjectValue",
        ),
    ),
)

_MODULE_IMPORT = re.compile(
    r"""(?:from\s*|require\s*\(\s*|import\s*\(\s*|import\s+)['"]([^'"]+)['"]"""
)
_ALL_MARKERS = tuple(marker for detector in DETECTORS for marker in detector.markers)


def _may_contain_flag(text: str) -> bool:
    for module in _MODULE_IMPORT.findall(text):
        lowered = module.lower()
        if any(marker in lowered for marker in _ALL_MARKERS):
            return True
    return False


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


def _module_matches(binding: ImportBinding | None, detector: _FlagDetector) -> bool:
    if binding is None:
        return False
    lowered = binding.module.lower()
    return any(marker in lowered for marker in detector.markers)


def _resolve_flag_name(
    parsed_source: bytes,
    node: Any | None,
    local_consts: dict[str, str],
) -> str | None:
    if node is None:
        return None
    literal = string_literal_value(parsed_source, node)
    if literal is not None:
        return literal
    if node.type == "identifier":
        return local_consts.get(node_text(parsed_source, node))
    return None


def _arguments(call: Any) -> list[Any]:
    args_node = next(
        (child for child in call.children if child.type == "arguments"), None
    )
    if args_node is None:
        return []
    return [
        child
        for child in args_node.children
        if child.type not in {"(", ")", ","}
    ]


def extract_flags(
    context: AnalysisContext,
    *,
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
) -> tuple[FlagIndex, ...]:
    """Scan the corpus for statically named feature-flag calls."""
    detections = list(context.projects)
    scan_root = Path(context.project_path)
    cache = _ParseCache()
    records: dict[Path, list[FlagRecord]] = {}
    unresolved: dict[Path, list[UnresolvedFlag]] = {}
    for detection in detections:
        root = _detection_dir(scan_root, detection)
        records.setdefault(root, [])
        unresolved.setdefault(root, [])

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
        if not _may_contain_flag(text):
            continue
        parsed = cache.get(path, text)
        if not parsed.ok or parsed.root is None:
            continue
        bindings = extract_import_bindings(parsed)
        local_consts = same_file_string_constants(parsed)
        imported_markers = [
            binding
            for binding in bindings.values()
            if any(marker in binding.module.lower() for marker in _ALL_MARKERS)
        ]
        if not imported_markers:
            continue
        try:
            rel_file = path.resolve().relative_to(project_dir.resolve()).as_posix()
        except ValueError:
            continue
        _scan_file(
            parsed,
            bindings=bindings,
            local_consts=local_consts,
            rel_file=rel_file,
            project_dir=project_dir,
            records=records[project_dir],
            unresolved=unresolved[project_dir],
        )

    indexes: list[FlagIndex] = []
    for root in sorted(records, key=lambda item: item.as_posix()):
        indexes.append(
            FlagIndex(
                project_root=root,
                records=tuple(
                    sorted(
                        records[root],
                        key=lambda item: (
                            item.source_file,
                            item.source_line,
                            item.flag,
                            item.call,
                        ),
                    )
                ),
                unresolved=tuple(
                    sorted(
                        unresolved[root],
                        key=lambda item: (item.source_file, item.source_line, item.call),
                    )
                ),
            )
        )
    return tuple(indexes)


def _detection_dir(scan_root: Path, detection: Any) -> Path:
    from rhumb.framework import resolve_project_dir

    return resolve_project_dir(scan_root.resolve(), detection.root).resolve()


def _scan_file(
    parsed: Any,
    *,
    bindings: dict[str, ImportBinding],
    local_consts: dict[str, str],
    rel_file: str,
    project_dir: Path,
    records: list[FlagRecord],
    unresolved: list[UnresolvedFlag],
) -> None:
    source_bytes = parsed.source_bytes

    def walk(node: Any) -> None:
        if node.type == "call_expression" and node.children:
            function = node.children[0]
            callee = node_text(source_bytes, function)
            object_name, property_name = _member_parts(source_bytes, function)
            call_name = property_name or callee
            detector = next(
                (
                    item
                    for item in DETECTORS
                    if call_name in item.callees
                    and (
                        (
                            object_name is not None
                            and _module_matches(bindings.get(object_name), item)
                        )
                        or (
                            object_name is None
                            and _module_matches(bindings.get(callee), item)
                        )
                        or (
                            object_name is not None
                            and any(
                                _module_matches(binding, item)
                                for binding in bindings.values()
                            )
                        )
                    )
                ),
                None,
            )
            if detector is not None:
                args = _arguments(node)
                flag = _resolve_flag_name(
                    source_bytes, args[0] if args else None, local_consts
                )
                line = node.start_point[0] + 1
                if flag is None:
                    unresolved.append(
                        UnresolvedFlag(
                            call=call_name,
                            source_file=rel_file,
                            source_line=line,
                            project_root=project_dir,
                        )
                    )
                else:
                    records.append(
                        FlagRecord(
                            flag=flag,
                            call=call_name,
                            source_file=rel_file,
                            source_line=line,
                            project_root=project_dir,
                        )
                    )
        for child in node.children:
            walk(child)

    walk(parsed.root)
