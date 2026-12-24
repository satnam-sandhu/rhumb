"""Build the ``rhumb.agent.v1`` bundle atomically.

All outputs are deterministic given the source tree and the pinned encoder:
JSONL is canonical (sorted keys, compact separators), ordering is specified per
file, and the manifest records counts and SHA-256 hashes for each output.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import uuid
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

from rhumb._version import __version__
from rhumb.analysis import AnalysisContext, run_prerequisites
from rhumb.bundle.chunking import (
    DEFAULT_CHUNK_TOKENS,
    DEFAULT_OVERLAP_TOKENS,
    MODEL_CONTEXT_TOKENS,
    chunk_source,
    language_for_path,
)
from rhumb.events import extract_events, link_source_file
from rhumb.flags import extract_flags
from rhumb.framework import iter_files, resolve_project_dir
from rhumb.handlers import SymbolIndex, extract_handlers
from rhumb.journey import extract_journeys
from rhumb.journeys.parse_js import parse_js_ts
from rhumb.journeys.paths import adjacency_with_evidence, build_graph_index
from rhumb.journeys.registry import get_extractor
from rhumb.journeys.types import Confidence, JourneyGraph, RouteNode

SCHEMA_VERSION = "rhumb.agent.v1"
OUTPUT_FILES = (
    "routes.jsonl",
    "journeys.jsonl",
    "mappings.jsonl",
    "chunks.jsonl",
    "embeddings.jsonl",
)
DEFAULT_MAX_FILES = 3000
DEFAULT_MAX_SCAN_FILE_BYTES = 512_000
DEFAULT_MAX_CHUNKS = 4000
CHUNK_EXTENSIONS = frozenset({".ts", ".tsx", ".js", ".jsx"})
SECRET_NAME_MARKERS = (
    "secret",
    "credential",
    "private_key",
    "private-key",
    "id_rsa",
    "id_ed25519",
)
SECRET_SUFFIXES = frozenset({".pem", ".key", ".p12", ".pfx"})
_IDENTIFIER = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$]*$")
_CONFIDENCE_ORDER = {"low": 0, "medium": 1, "high": 2}


class BundleError(RuntimeError):
    """The bundle could not be built or failed validation."""


@dataclass(frozen=True)
class _RouteMeta:
    record: dict[str, Any]
    graph: JourneyGraph
    project_dir: Path
    project_rel: str
    project_file: str
    url_path: str


@dataclass
class _EncoderConfig:
    encoder: Any
    model: str
    revision: str
    provider: str


def build_agent_bundle(
    repo_path: str | Path,
    output_dir: str | Path,
    *,
    encoder: Any | None = None,
    encoder_info: Any | None = None,
    max_files: int = DEFAULT_MAX_FILES,
    max_scan_file_bytes: int = DEFAULT_MAX_SCAN_FILE_BYTES,
    max_chunks: int = DEFAULT_MAX_CHUNKS,
    chunk_tokens: int = DEFAULT_CHUNK_TOKENS,
    overlap_tokens: int = DEFAULT_OVERLAP_TOKENS,
    generated_at: str | None = None,
) -> dict[str, Any]:
    """Build, validate, and atomically publish a bundle to ``output_dir``."""
    repo_root = Path(repo_path).resolve()
    if not repo_root.is_dir():
        raise BundleError(f"Repository path is not a directory: {repo_path}")
    if max_files < 0 or max_scan_file_bytes < 0 or max_chunks < 0:
        raise BundleError("bundle limits must be non-negative")

    context = run_prerequisites(repo_root)
    graphs = extract_journeys(context)
    config = _resolve_encoder(encoder, encoder_info)

    warnings: set[str] = set()
    for detection in context.projects:
        if get_extractor(detection.framework) is None:
            root = _project_rel(repo_root, _detection_dir(repo_root, detection))
            warnings.add(
                f"framework not registered: {root} ({detection.framework})"
            )
    routes, route_meta, route_duplicates = _build_routes(repo_root, graphs, warnings)
    journeys = _build_journeys(repo_root, graphs, route_meta, warnings)
    mappings, mapping_aux = _build_mappings(
        repo_root,
        context,
        graphs,
        route_meta,
        warnings,
        route_duplicates=route_duplicates,
    )
    chunks, truncation = _build_chunks(
        repo_root,
        routes,
        journeys,
        mappings,
        mapping_aux,
        config,
        max_files=max_files,
        max_scan_file_bytes=max_scan_file_bytes,
        max_chunks=max_chunks,
        chunk_tokens=chunk_tokens,
        overlap_tokens=overlap_tokens,
        warnings=warnings,
    )
    embeddings, dimension = _build_embeddings(chunks, config)

    manifest = _build_manifest(
        repo_root,
        context,
        config,
        routes,
        journeys,
        mappings,
        chunks,
        embeddings,
        dimension=dimension,
        max_files=max_files,
        max_scan_file_bytes=max_scan_file_bytes,
        max_chunks=max_chunks,
        chunk_tokens=chunk_tokens,
        overlap_tokens=overlap_tokens,
        truncation=truncation,
        generated_at=generated_at,
        warnings=sorted(warnings),
    )

    output = Path(output_dir)
    _publish_atomically(
        output,
        {
            "routes.jsonl": routes,
            "journeys.jsonl": journeys,
            "mappings.jsonl": mappings,
            "chunks.jsonl": chunks,
            "embeddings.jsonl": embeddings,
        },
        manifest,
    )
    return manifest


def _resolve_encoder(encoder: Any, encoder_info: Any) -> _EncoderConfig:
    if encoder is None:
        from rhumb.query.model import ModelUnavailable, load_encoder

        try:
            encoder, info = load_encoder()
        except ModelUnavailable as exc:
            raise BundleError(str(exc)) from exc
    else:
        info = encoder_info

    name = None
    revision = ""
    provider = "model2vec"
    if info is not None:
        if isinstance(info, Mapping):
            name = info.get("name")
            revision = info.get("revision") or ""
            provider = info.get("provider") or provider
        elif isinstance(info, (tuple, list)):
            name = info[0] if info else None
            revision = info[1] if len(info) > 1 else ""
        else:
            name = getattr(info, "name", None)
            revision = getattr(info, "revision", "") or ""
            provider = getattr(info, "provider", provider)
    if not name:
        name = "rhumb-local"
    return _EncoderConfig(
        encoder=encoder,
        model=str(name),
        revision=str(revision or ""),
        provider=str(provider),
    )


# --- tokenizer + vectors -------------------------------------------------


def _token_counter(encoder: Any) -> Callable[[str], int]:
    model = getattr(encoder, "_model", None)
    tokenizer = getattr(model, "tokenizer", None)
    if tokenizer is None:
        return lambda text: len(text.split())

    def count(text: str) -> int:
        if not text:
            return 0
        truncation = getattr(tokenizer, "truncation", None)
        try:
            if hasattr(tokenizer, "no_truncation"):
                tokenizer.no_truncation()
            encoded = tokenizer.encode(text, add_special_tokens=False)
            return len(encoded.ids)
        except Exception:
            return len(text.split())
        finally:
            if truncation is not None:
                try:
                    tokenizer.enable_truncation(
                        max_length=truncation.get("max_length", MODEL_CONTEXT_TOKENS),
                        stride=truncation.get("stride", 0),
                        strategy=truncation.get("strategy", "longest_first"),
                        direction=truncation.get("direction", "right"),
                    )
                except Exception:
                    pass

    return count


def _normalize_vector(vector: Sequence[Any], dimension: int) -> list[float]:
    try:
        values = [float(item) for item in vector]
    except (TypeError, ValueError) as exc:
        raise BundleError("embedding contains a non-numeric value") from exc
    if len(values) != dimension:
        raise BundleError(
            f"embedding vector length {len(values)} does not match dimension {dimension}"
        )
    if any(not math.isfinite(item) for item in values):
        raise BundleError("embedding contains a non-finite value")
    norm = math.sqrt(sum(item * item for item in values))
    if not math.isfinite(norm) or norm <= 0.0:
        raise BundleError("embedding vector has zero or non-finite norm")
    normalized = [item / norm for item in values]
    check = math.sqrt(sum(item * item for item in normalized))
    if abs(check - 1.0) > 1e-3:
        raise BundleError("embedding vector could not be L2-normalized")
    return normalized


def _build_embeddings(
    chunks: list[dict[str, Any]],
    config: _EncoderConfig,
) -> tuple[list[dict[str, Any]], int]:
    dimension: int | None = None
    vectors: list[list[float]] = []
    batch_size = 64

    try:
        if not chunks:
            probe = config.encoder.encode(["dimension probe"])
            if not probe or len(probe) != 1:
                raise BundleError("embedding encoder returned no vector for probe input")
            dimension = len(probe[0])
            if dimension <= 0:
                raise BundleError("embedding encoder returned an empty vector")
            vectors = []
        else:
            for offset in range(0, len(chunks), batch_size):
                batch = chunks[offset : offset + batch_size]
                texts = [chunk["chunk_text"] for chunk in batch]
                encoded = config.encoder.encode(texts)
                if encoded is None or len(encoded) != len(batch):
                    raise BundleError(
                        "embedding encoder returned a partial batch "
                        f"({0 if encoded is None else len(encoded)}/{len(batch)})"
                    )
                for vector in encoded:
                    if dimension is None:
                        dimension = len(vector)
                        if dimension <= 0:
                            raise BundleError("embedding encoder returned empty vectors")
                    vectors.append(_normalize_vector(vector, dimension))
    except BundleError:
        raise
    except Exception as exc:
        raise BundleError(f"embedding generation failed: {exc}") from exc

    if dimension is None:
        raise BundleError("embedding dimension could not be determined")

    rows = []
    for chunk, vector in zip(chunks, vectors):
        rows.append(
            {
                "chunk_id": chunk["chunk_id"],
                "content_hash": chunk["content_hash"],
                "embedding_model": config.model,
                "embedding_dim": dimension,
                "embedding": vector,
            }
        )
    if len(rows) != len(chunks):
        raise BundleError("embedding row count does not match chunk count")
    return rows, dimension


# --- repo / path helpers -------------------------------------------------


def _project_rel(repo_root: Path, project_dir: Path) -> str:
    directory = Path(project_dir).resolve()
    try:
        rel = directory.relative_to(repo_root)
    except ValueError:
        return "."
    return "." if not rel.parts else rel.as_posix()


def _detection_dir(repo_root: Path, detection: Any) -> Path:
    return resolve_project_dir(repo_root, detection.root).resolve()


def _repo_relative_existing(
    repo_root: Path,
    project_dir: Path,
    raw: str | None,
) -> str | None:
    if not raw:
        return None
    path = Path(raw)
    target = path if path.is_absolute() else project_dir / path
    try:
        resolved = target.resolve()
        rel = resolved.relative_to(repo_root)
    except (OSError, ValueError):
        return None
    if not resolved.is_file():
        return None
    return rel.as_posix()


def _project_relative_file(project_dir: Path, raw: str | None) -> str | None:
    if not raw:
        return None
    path = Path(raw)
    if path.is_absolute():
        try:
            return path.resolve().relative_to(project_dir.resolve()).as_posix()
        except (OSError, ValueError):
            return None
    return path.as_posix()


def _display_route_path(path: str) -> str:
    """Contract paths always start with ``/`` (Rhumb stores wildcard as ``*``)."""
    return path if path.startswith("/") else "/" + path


def _route_id(project_rel: str, path: str) -> str:
    return f"route:{project_rel}:{_display_route_path(path)}"


def _journey_id(project_rel: str, end_route: str) -> str:
    return f"journey:{project_rel}:{end_route}"


def _normalize_event_name(name: str) -> str:
    normalized = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")
    return normalized


# --- routes --------------------------------------------------------------


def _dynamic_segments(path: str) -> list[str]:
    segments: list[str] = []
    for raw in path.split("/"):
        if not raw:
            continue
        match = re.match(r"^\[\[?(?:\.\.\.)?([^\]]+)\]\]?$", raw)
        if match is None:
            match = re.match(r"^:([^()]+)(?:\(.*\))?$", raw)
        if match is None and raw.startswith("$") and len(raw) > 1:
            name = raw[1:]
            if "(" in name:
                name = name.split("(", 1)[0]
            if name:
                segments.append(name)
            continue
        if match is not None:
            name = match.group(1).strip()
            if name and name not in {"*", "..."}:
                segments.append(name)
    return segments


def _default_component_info(
    repo_root: Path,
    path: str | None,
    cache: dict[str, tuple[str | None, int | None]],
) -> tuple[str | None, int | None]:
    if not path:
        return None, None
    if path in cache:
        return cache[path]
    parsed = parse_js_ts(repo_root / path)
    symbol: str | None = None
    symbol_line: int | None = None
    if parsed.ok and parsed.root is not None:
        source_bytes = parsed.source_bytes
        declaration_lines: dict[str, int] = {}

        def node_text_local(node: Any) -> str:
            return source_bytes[node.start_byte : node.end_byte].decode("utf-8")

        def declaration_info(node: Any) -> tuple[str | None, int | None]:
            if node is None:
                return None, None
            if node.type in {"function_declaration", "class_declaration"}:
                name = node.child_by_field_name("name")
                return (
                    (node_text_local(name), node.start_point[0] + 1)
                    if name is not None
                    else (None, None)
                )
            if node.type in {"lexical_declaration", "variable_declaration"}:
                for child in node.children:
                    if child.type == "variable_declarator":
                        name = child.child_by_field_name("name")
                        if name is not None and name.type == "identifier":
                            return node_text_local(name), child.start_point[0] + 1
            return None, None

        def collect_declarations(node: Any) -> None:
            if node.type in {"function_declaration", "class_declaration"}:
                name = node.child_by_field_name("name")
                if name is not None:
                    declaration_lines.setdefault(
                        node_text_local(name), node.start_point[0] + 1
                    )
            elif node.type == "variable_declarator":
                name = node.child_by_field_name("name")
                if name is not None and name.type == "identifier":
                    declaration_lines.setdefault(
                        node_text_local(name), node.start_point[0] + 1
                    )
            for child in node.children:
                collect_declarations(child)

        collect_declarations(parsed.root)

        def route_component_property(node: Any) -> tuple[str, int] | None:
            """Find ``Route = createFileRoute(...)({ component: Home })``."""
            if node.type == "variable_declarator":
                name = node.child_by_field_name("name")
                if name is None or node_text_local(name) != "Route":
                    return None
                stack = list(node.children)
                while stack:
                    current = stack.pop()
                    if current.type == "pair":
                        key = current.child_by_field_name("key")
                        value = current.child_by_field_name("value")
                        if (
                            key is not None
                            and value is not None
                            and node_text_local(key).strip("'\"") == "component"
                            and value.type == "identifier"
                        ):
                            component_name = node_text_local(value)
                            line = declaration_lines.get(
                                component_name, current.start_point[0] + 1
                            )
                            return component_name, line
                    stack.extend(current.children)
            for child in node.children:
                found = route_component_property(child)
                if found is not None:
                    return found
            return None

        component_property = route_component_property(parsed.root)
        if component_property is not None:
            symbol, symbol_line = component_property

        def default_export_info(node: Any) -> tuple[str | None, int | None]:
            if not node_text_local(node).lstrip().startswith("export default"):
                return None, None
            declaration = node.child_by_field_name("declaration")
            if declaration is not None:
                name, line = declaration_info(declaration)
                if name:
                    return name, line
            for part in node.children:
                if part.type == "identifier":
                    name = node_text_local(part)
                    return name, declaration_lines.get(name, node.start_point[0] + 1)
                if part.type in {"arrow_function", "parenthesized_expression"}:
                    break
            return None, None

        if symbol is None:
            for child in parsed.root.children:
                if child.type == "export_statement":
                    name, line = default_export_info(child)
                    if name:
                        symbol, symbol_line = name, line
                        break
            if symbol is None:
                for child in parsed.root.children:
                    if child.type == "export_statement":
                        declaration = child.child_by_field_name("declaration")
                        if declaration is None:
                            continue
                        name, line = declaration_info(declaration)
                        if name:
                            symbol, symbol_line = name, line
                            break
                    if child.type in {"function_declaration", "class_declaration"}:
                        name, line = declaration_info(child)
                        if name and symbol is None:
                            symbol, symbol_line = name, line
    cache[path] = (symbol, symbol_line)
    return symbol, symbol_line


def _route_kind(route: RouteNode, framework: str, source_file: str | None) -> str:
    if framework == "expo-router":
        return "screen"
    filename = Path(source_file or route.source_file or "").name.lower()
    stem = Path(filename).stem
    path = route.url_path
    if stem in {"layout", "_layout"} or ".layout." in filename:
        return "layout"
    if (
        path == "/api"
        or path.startswith("/api/")
        or "/api/" in (source_file or "")
        or (
            filename in {"route.ts", "route.tsx", "route.js", "route.jsx"}
            and (path.startswith("/api") or "/api/" in (source_file or ""))
        )
    ):
        return "api"
    return "page"


def _route_label(path: str) -> str:
    parts = [segment for segment in path.split("/") if segment]
    if not parts:
        return "Home"
    static_parts = []
    for segment in parts:
        if _dynamic_segments("/" + segment):
            continue
        if segment.startswith("(") and segment.endswith(")"):
            continue
        static_parts.append(segment)
    chosen = static_parts[-1] if static_parts else parts[-1]
    chosen = re.sub(r"^\[\[?|\.\.\.|[\]]\]?$", "", chosen)
    words = re.split(r"[-_]+", chosen)
    label = " ".join(word[:1].upper() + word[1:] for word in words if word)
    return label or "Home"


def _build_routes(
    repo_root: Path,
    graphs: Sequence[JourneyGraph],
    warnings: set[str],
) -> tuple[
    list[dict[str, Any]],
    dict[tuple[Path, str], _RouteMeta],
    list[dict[str, Any]],
]:
    routes: list[dict[str, Any]] = []
    meta: dict[tuple[Path, str], _RouteMeta] = {}
    meta_by_record: dict[int, _RouteMeta] = {}
    symbol_cache: dict[str, tuple[str | None, int | None]] = {}
    duplicate_gaps: list[dict[str, Any]] = []

    for graph in graphs:
        project_dir = Path(graph.project_root).resolve()
        project_rel = _project_rel(repo_root, project_dir)
        paths = {route.url_path for route in graph.routes}

        redirects: dict[str, set[str]] = defaultdict(set)
        for edge in graph.edges:
            if (
                edge.kind == "redirect"
                and edge.from_path
                and edge.from_path != edge.to_path
                and edge.from_path in paths
                and edge.to_path in paths
            ):
                redirects[edge.to_path].add(edge.from_path)

        for route in graph.routes:
            raw_source_repo = _repo_relative_existing(
                repo_root, project_dir, route.source_file
            )
            component_path = (
                _repo_relative_existing(repo_root, project_dir, route.component)
                if route.component and not _IDENTIFIER.match(route.component)
                else None
            )
            source_repo = component_path or raw_source_repo
            if source_repo is None:
                warnings.add(
                    f"route source file missing: {_route_id(project_rel, route.url_path)}"
                )
            symbol: str | None = None
            symbol_line: int | None = None
            if route.component and _IDENTIFIER.match(route.component):
                symbol = route.component
            elif source_repo is not None:
                symbol, symbol_line = _default_component_info(
                    repo_root, source_repo, symbol_cache
                )
            source_line: int | None = None
            if source_repo is not None:
                if component_path is not None and symbol_line is not None:
                    source_line = symbol_line
                elif route.source_line >= 1:
                    source_line = route.source_line
                else:
                    source_line = 1

            parent: str | None = None
            candidates = [
                other
                for other in paths
                if other != route.url_path
                and other != "/"
                and route.url_path.startswith(other.rstrip("/") + "/")
            ]
            if candidates:
                parent = _display_route_path(max(candidates, key=len))

            display_path = _display_route_path(route.url_path)
            record = {
                "route_id": _route_id(project_rel, route.url_path),
                "project_root": project_rel,
                "framework": graph.framework,
                "path": display_path,
                "source_file": source_repo,
                "source_line": source_line,
                "source_symbol": symbol,
                "kind": _route_kind(route, graph.framework, source_repo),
                "parent_route": parent,
                "dynamic_segments": _dynamic_segments(display_path),
                "redirects_from": sorted(
                    _display_route_path(item)
                    for item in redirects.get(route.url_path, ())
                ),
                "confidence": route.confidence.value,
            }
            routes.append(record)
            meta_item = _RouteMeta(
                record=record,
                graph=graph,
                project_dir=project_dir,
                project_rel=project_rel,
                project_file=route.source_file,
                url_path=route.url_path,
            )
            meta[(project_dir, route.url_path)] = meta_item
            meta_by_record[id(record)] = meta_item

    # ``route_id`` is the consumer key and must be unique. Some extractors emit
    # multiple low-confidence placeholder routes for the same path (dynamic
    # path expressions collapse to ``/``). Keep the strongest deterministic
    # candidate, surface a warning, and record a gap for every dropped route.
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for record in routes:
        grouped[record["route_id"]].append(record)

    rank = {"low": 0, "medium": 1, "high": 2}

    def candidate_key(record: Mapping[str, Any]) -> tuple[Any, ...]:
        return (
            -rank.get(str(record.get("confidence")), 0),
            record.get("source_file") is None,
            record.get("source_file") or "",
            record.get("source_line") or 0,
            record.get("source_symbol") or "",
        )

    unique_routes: list[dict[str, Any]] = []
    for route_id, candidates in grouped.items():
        if len(candidates) == 1:
            unique_routes.append(candidates[0])
            continue
        ordered = sorted(candidates, key=candidate_key)
        keep = ordered[0]
        unique_routes.append(keep)
        warnings.add(
            f"duplicate route id collapsed: {route_id} ({len(candidates)} candidates)"
        )
        for dropped in ordered[1:]:
            duplicate_gaps.append(
                {
                    "project_root": dropped["project_root"],
                    "message": (
                        f"duplicate route path collapsed: {dropped['path']} "
                        f"(kept {keep.get('source_file') or 'unresolved'})"
                    ),
                    "file": dropped.get("source_file"),
                    "line": dropped.get("source_line"),
                    "confidence": "low",
                }
            )

    # Rebuild route_meta from the surviving records only.
    surviving_meta: dict[tuple[Path, str], _RouteMeta] = {}
    for record in unique_routes:
        item = meta_by_record[id(record)]
        surviving_meta[(item.project_dir, item.url_path)] = item

    unique_routes.sort(key=lambda row: (row["path"], row["project_root"]))
    return unique_routes, surviving_meta, duplicate_gaps


# --- journeys ------------------------------------------------------------


def _via_for_edge_kind(kind: str) -> str:
    if kind in {"link", "anchor", "nav_config"}:
        return "link"
    if kind == "redirect":
        return "redirect"
    if kind == "navigate":
        return "router_push"
    return "unknown"


def _min_confidence(values: Iterable[str]) -> str:
    ordered = sorted(values, key=lambda value: _CONFIDENCE_ORDER.get(value, 0))
    return ordered[0] if ordered else "high"


def _build_journeys(
    repo_root: Path,
    graphs: Sequence[JourneyGraph],
    route_meta: dict[tuple[Path, str], _RouteMeta],
    warnings: set[str],
) -> list[dict[str, Any]]:
    journeys: list[dict[str, Any]] = []

    for graph in graphs:
        project_dir = Path(graph.project_root).resolve()
        project_rel = _project_rel(repo_root, project_dir)
        graph_index = build_graph_index(graph)
        adjacency_cache: dict[str, dict[Any, Any]] = {}

        grouped: dict[str, list[tuple[str, ...]]] = defaultdict(list)
        seen: dict[str, set[tuple[str, ...]]] = defaultdict(set)
        for journey in graph.journeys:
            steps = tuple(journey.steps)
            if len(steps) < 2:
                continue
            end = steps[-1]
            if steps in seen[end]:
                continue
            seen[end].add(steps)
            grouped[end].append(steps)

        for end_route, path_list in grouped.items():
            display_end = _display_route_path(end_route)
            end_meta = route_meta.get((project_dir, end_route))
            end_route_id = (
                end_meta.record["route_id"]
                if end_meta is not None
                else _route_id(project_rel, end_route)
            )
            journey_id = _journey_id(project_rel, display_end)
            paths_payload = []
            confidence_values: list[str] = []

            for path_index, steps in enumerate(path_list):
                start = steps[0]
                if start not in adjacency_cache:
                    adjacency_cache[start] = adjacency_with_evidence(
                        graph_index, start=start
                    )
                adjacency = adjacency_cache[start]
                step_rows = []
                for index, route_path in enumerate(steps):
                    step_meta = route_meta.get((project_dir, route_path))
                    via = None
                    if index > 0:
                        edges = adjacency.get((steps[index - 1], route_path), ())
                        if edges:
                            via = _via_for_edge_kind(edges[0].kind)
                            confidence_values.append(edges[0].confidence.value)
                    step_rows.append(
                        {
                            "index": index,
                            "route": _display_route_path(route_path),
                            "route_id": step_meta.record["route_id"]
                            if step_meta is not None
                            else None,
                            "source_file": step_meta.record["source_file"]
                            if step_meta is not None
                            else None,
                            "source_line": step_meta.record["source_line"]
                            if step_meta is not None
                            else None,
                            "via": via,
                        }
                    )
                    if step_meta is not None:
                        confidence_values.append(step_meta.record["confidence"])
                paths_payload.append(
                    {
                        "path_id": f"{journey_id}:path:{path_index}",
                        "step_count": len(step_rows),
                        "routes": [_display_route_path(item) for item in steps],
                        "steps": step_rows,
                    }
                )

            journeys.append(
                {
                    "journey_id": journey_id,
                    "project_root": project_rel,
                    "framework": graph.framework,
                    "end_route": display_end,
                    "end_route_id": end_route_id,
                    "label": _route_label(end_route),
                    "source_file": end_meta.record["source_file"]
                    if end_meta is not None
                    else None,
                    "source_line": end_meta.record["source_line"]
                    if end_meta is not None
                    else None,
                    "confidence": _min_confidence(confidence_values),
                    "paths": paths_payload,
                }
            )

    journeys.sort(key=lambda row: (row["end_route"], row["project_root"]))
    return journeys


# --- mappings ------------------------------------------------------------


def _build_mappings(
    repo_root: Path,
    context: AnalysisContext,
    graphs: Sequence[JourneyGraph],
    route_meta: dict[tuple[Path, str], _RouteMeta],
    warnings: set[str],
    *,
    route_duplicates: Sequence[Mapping[str, Any]] = (),
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    graph_by_dir = {
        Path(graph.project_root).resolve(): graph for graph in graphs
    }
    project_rel_by_dir = {
        Path(graph.project_root).resolve(): _project_rel(
            repo_root, Path(graph.project_root)
        )
        for graph in graphs
    }
    for detection in context.projects:
        directory = _detection_dir(repo_root, detection)
        project_rel_by_dir.setdefault(
            directory, _project_rel(repo_root, directory)
        )

    symbol_indexes: dict[Path, SymbolIndex] = {}

    def symbols_for(project_dir: Path) -> SymbolIndex:
        directory = project_dir.resolve()
        if directory not in symbol_indexes:
            symbol_indexes[directory] = SymbolIndex(directory)
        return symbol_indexes[directory]

    def linked_route_ids(project_dir: Path, project_file: str | None) -> list[str]:
        if not project_file:
            return []
        graph = graph_by_dir.get(project_dir.resolve())
        if graph is None:
            return []
        project_rel = project_rel_by_dir[project_dir.resolve()]
        return sorted(
            _route_id(project_rel, path)
            for path in link_source_file(graph, project_file)
        )

    rows: list[dict[str, Any]] = []
    event_aux: list[dict[str, Any]] = []
    flag_aux: list[tuple[str | None, int | None]] = []
    handler_aux: list[tuple[str | None, int | None]] = []

    # --- events ---
    try:
        event_scan = extract_events(context)
    except Exception as exc:
        raise BundleError(f"event extraction failed: {exc}") from exc
    for index in event_scan.indexes:
        project_dir = Path(index.project_root).resolve()
        project_rel = project_rel_by_dir.get(project_dir)
        if project_rel is None:
            project_rel = _project_rel(repo_root, project_dir)
        graph = graph_by_dir.get(project_dir)
        for record in index.records:
            file_repo = _repo_relative_existing(
                repo_root, project_dir, record.source_file
            )
            route_ids = linked_route_ids(project_dir, record.source_file)
            project_file = _project_relative_file(project_dir, record.source_file)
            surface = None
            if file_repo is not None and project_file is not None:
                surface = symbols_for(project_dir).symbol_at(
                    project_dir / project_file, record.source_line
                )
            callee_tail = record.callee.rsplit(".", 1)[-1].lower()
            method = (
                callee_tail
                if callee_tail in {"capture", "track", "exposure", "identify"}
                else {"posthog": "capture", "segment": "track", "firebase": "track"}.get(
                    record.detector, "capture"
                )
            )
            row = {
                "kind": "event_capture",
                "project_root": project_rel,
                "event": record.name,
                "name_norm": _normalize_event_name(record.name),
                "method": method,
                "file": file_repo,
                "line": record.source_line if file_repo is not None else None,
                "surface": surface,
                "route_ids": route_ids,
                "status": "present",
            }
            rows.append(row)
            event_aux.append({"file": file_repo, "line": row["line"], "event": record.name})

    # --- feature flags ---
    try:
        flag_indexes = extract_flags(context)
    except Exception as exc:
        raise BundleError(f"feature-flag extraction failed: {exc}") from exc
    for index in flag_indexes:
        project_dir = Path(index.project_root).resolve()
        project_rel = project_rel_by_dir.get(
            project_dir, _project_rel(repo_root, project_dir)
        )
        for record in index.records:
            file_repo = _repo_relative_existing(
                repo_root, project_dir, record.source_file
            )
            row = {
                "kind": "feature_flag",
                "project_root": project_rel,
                "flag": record.flag,
                "call": record.call,
                "file": file_repo,
                "line": record.source_line if file_repo is not None else None,
                "route_ids": linked_route_ids(project_dir, record.source_file),
            }
            rows.append(row)
            flag_aux.append((file_repo, row["line"]))
        for item in index.unresolved:
            file_repo = _repo_relative_existing(
                repo_root, project_dir, item.source_file
            )
            row = {
                "kind": "gap",
                "project_root": project_rel,
                "message": f"unresolved feature flag name ({item.call})",
                "file": file_repo,
                "line": item.source_line if file_repo is not None else None,
                "confidence": "low",
                "route_ids": [],
            }
            rows.append(row)

    # --- handlers: static heuristics ---
    try:
        handler_candidates = extract_handlers(context)
    except Exception as exc:
        raise BundleError(f"handler extraction failed: {exc}") from exc
    for candidate in handler_candidates:
        project_dir = Path(candidate.project_root).resolve()
        project_rel = project_rel_by_dir.get(
            project_dir, _project_rel(repo_root, project_dir)
        )
        file_repo = _repo_relative_existing(
            repo_root, project_dir, candidate.source_file
        )
        row = {
            "kind": "handler_candidate",
            "project_root": project_rel,
            "file": file_repo,
            "line": candidate.source_line if file_repo is not None else None,
            "symbol": candidate.symbol,
            "handler_kind": candidate.handler_kind,
            "route_ids": linked_route_ids(project_dir, candidate.source_file),
        }
        rows.append(row)
        handler_aux.append((file_repo, row["line"]))

    # --- handlers: navigation from existing journey edges ---
    for graph in graphs:
        project_dir = Path(graph.project_root).resolve()
        project_rel = project_rel_by_dir.get(
            project_dir, _project_rel(repo_root, project_dir)
        )
        for edge in graph.edges:
            if edge.kind not in {"link", "navigate", "anchor", "redirect"}:
                continue
            file_repo = _repo_relative_existing(
                repo_root, project_dir, edge.source_file
            )
            if file_repo is None:
                continue
            project_file = _project_relative_file(project_dir, edge.source_file)
            symbol = None
            if project_file is not None:
                symbol = symbols_for(project_dir).symbol_at(
                    project_dir / project_file, edge.source_line
                )
            route_ids: list[str] = []
            if edge.from_path:
                route_ids = [_route_id(project_rel, edge.from_path)]
            else:
                route_ids = linked_route_ids(project_dir, edge.source_file)
            row = {
                "kind": "handler_candidate",
                "project_root": project_rel,
                "file": file_repo,
                "line": edge.source_line,
                "symbol": symbol,
                "handler_kind": "navigation",
                "route_ids": sorted(set(route_ids)),
            }
            rows.append(row)
            handler_aux.append((file_repo, row["line"]))

    # --- duplicate-route audit gaps ---
    for duplicate in route_duplicates:
        rows.append(
            {
                "kind": "gap",
                "project_root": duplicate["project_root"],
                "message": duplicate["message"],
                "file": duplicate.get("file"),
                "line": duplicate.get("line"),
                "confidence": duplicate.get("confidence", "low"),
                "route_ids": [],
            }
        )

    # --- journey gaps ---
    for graph in graphs:
        project_dir = Path(graph.project_root).resolve()
        project_rel = project_rel_by_dir.get(
            project_dir, _project_rel(repo_root, project_dir)
        )
        for gap in graph.gaps:
            file_repo = _repo_relative_existing(
                repo_root, project_dir, gap.source_file
            )
            rows.append(
                {
                    "kind": "gap",
                    "project_root": project_rel,
                    "message": gap.message,
                    "file": file_repo,
                    "line": gap.source_line
                    if file_repo is not None and gap.source_line is not None
                    else None,
                    "confidence": gap.confidence.value,
                    "route_ids": [],
                }
            )

    # Dedupe on natural key, then sort.
    deduped: dict[tuple[Any, ...], dict[str, Any]] = {}
    for row in rows:
        natural = row.get("event") or row.get("flag") or row.get("message") or row.get("symbol") or ""
        key = (
            row["kind"],
            row["project_root"],
            row.get("file"),
            row.get("line"),
            natural,
            row.get("method") or row.get("call") or row.get("handler_kind") or "",
        )
        deduped.setdefault(key, row)

    def sort_key(row: Mapping[str, Any]) -> tuple[Any, ...]:
        file = row.get("file")
        line = row.get("line")
        natural = (
            row.get("event")
            or row.get("flag")
            or row.get("message")
            or row.get("symbol")
            or ""
        )
        return (
            row["kind"],
            file is None,
            file or "",
            line is None,
            line or 0,
            str(natural),
        )

    mappings = sorted(deduped.values(), key=sort_key)
    aux = {
        "events": event_aux,
        "flags": flag_aux,
        "handlers": handler_aux,
    }
    return mappings, aux


# --- chunks --------------------------------------------------------------


def _is_sensitive_name(name: str) -> bool:
    lowered = name.lower()
    if lowered.startswith(".env") or lowered in {".npmrc", ".pypirc"}:
        return True
    if Path(lowered).suffix in SECRET_SUFFIXES:
        return True
    return any(marker in lowered for marker in SECRET_NAME_MARKERS)


def _candidate_files(
    repo_root: Path,
    max_scan_file_bytes: int,
    warnings: set[str],
) -> list[str]:
    candidates: list[str] = []
    for path in iter_files(
        repo_root, extra_skip=("vendor", "third_party", "generated", "__generated__")
    ):
        name = path.name
        if _is_sensitive_name(name):
            continue
        if path.suffix.lower() not in CHUNK_EXTENSIONS:
            continue
        if ".gen." in path.name.lower():
            continue
        try:
            if path.is_symlink():
                resolved = path.resolve()
                if not resolved.is_relative_to(repo_root):
                    continue
            if path.stat().st_size > max_scan_file_bytes:
                rel = path.relative_to(repo_root).as_posix()
                warnings.add(f"skipped over-size file: {rel}")
                continue
        except OSError:
            continue
        without_links = path.relative_to(repo_root)
        candidates.append(without_links.as_posix())
    return sorted(set(candidates))


def _prioritize_candidates(
    candidates: Sequence[str],
    routes: Sequence[Mapping[str, Any]],
    mappings: Sequence[Mapping[str, Any]],
) -> list[str]:
    route_files = {
        row["source_file"]
        for row in routes
        if isinstance(row.get("source_file"), str)
    }
    mapping_files = {
        row["file"]
        for row in mappings
        if isinstance(row.get("file"), str)
    }
    first = sorted(path for path in candidates if path in route_files)
    first_set = set(first)
    second = sorted(
        path for path in candidates if path in mapping_files and path not in first_set
    )
    second_set = set(second)
    third = sorted(
        path
        for path in candidates
        if path not in first_set and path not in second_set
    )
    return first + second + third


def _build_chunks(
    repo_root: Path,
    routes: Sequence[Mapping[str, Any]],
    journeys: Sequence[Mapping[str, Any]],
    mappings: Sequence[Mapping[str, Any]],
    mapping_aux: Mapping[str, Any],
    config: _EncoderConfig,
    *,
    max_files: int,
    max_scan_file_bytes: int,
    max_chunks: int,
    chunk_tokens: int,
    overlap_tokens: int,
    warnings: set[str],
) -> tuple[list[dict[str, Any]], dict[str, bool]]:
    count_tokens = _token_counter(config.encoder)
    candidates = _candidate_files(repo_root, max_scan_file_bytes, warnings)
    prioritized = _prioritize_candidates(candidates, routes, mappings)
    truncated_files = len(prioritized) > max_files
    selected = prioritized[:max_files] if truncated_files else prioritized

    route_ids_by_file: dict[str, set[str]] = defaultdict(set)
    for row in routes:
        if isinstance(row.get("source_file"), str):
            route_ids_by_file[row["source_file"]].add(row["route_id"])

    journey_ids_by_route: dict[str, set[str]] = defaultdict(set)
    for journey in journeys:
        for path in journey["paths"]:
            for step in path["steps"]:
                if step.get("route_id"):
                    journey_ids_by_route[step["route_id"]].add(journey["journey_id"])

    events_by_file: dict[str, list[tuple[int, str]]] = defaultdict(list)
    for item in mapping_aux.get("events", []):
        if item["file"] and item["line"]:
            events_by_file[item["file"]].append((item["line"], item["event"]))
    flags_by_file: dict[str, list[int]] = defaultdict(list)
    for file, line in mapping_aux.get("flags", []):
        if file and line:
            flags_by_file[file].append(line)
    handlers_by_file: dict[str, list[int]] = defaultdict(list)
    for file, line in mapping_aux.get("handlers", []):
        if file and line:
            handlers_by_file[file].append(line)

    chunks: list[dict[str, Any]] = []
    truncated_chunks = False

    for file_path in selected:
        try:
            source = (repo_root / file_path).read_bytes().decode("utf-8")
        except (OSError, UnicodeDecodeError):
            warnings.add(f"skipped undecodable file: {file_path}")
            continue
        text_chunks = chunk_source(
            source,
            count_tokens=count_tokens,
            max_tokens=chunk_tokens,
            overlap_tokens=overlap_tokens,
            context_limit=MODEL_CONTEXT_TOKENS,
        )
        for text_chunk in text_chunks:
            if text_chunk.oversized:
                warnings.add(
                    "line exceeds embedding context (emitted as single-line chunk): "
                    f"{file_path}:{text_chunk.start_line}"
                )

        route_ids = sorted(route_ids_by_file.get(file_path, ()))
        journey_ids = sorted(
            {
                journey_id
                for route_id in route_ids
                for journey_id in journey_ids_by_route.get(route_id, ())
            }
        )
        for text_chunk in text_chunks:
            if len(chunks) >= max_chunks:
                truncated_chunks = True
                break
            event_names = sorted(
                {
                    name
                    for line, name in events_by_file.get(file_path, ())
                    if text_chunk.start_line <= line <= text_chunk.end_line
                }
            )
            reasons = {"coverage"}
            if route_ids:
                reasons.add("route_source")
            if event_names:
                reasons.add("event_capture")
            if any(
                text_chunk.start_line <= line <= text_chunk.end_line
                for line in flags_by_file.get(file_path, ())
            ):
                reasons.add("feature_flag")
            if any(
                text_chunk.start_line <= line <= text_chunk.end_line
                for line in handlers_by_file.get(file_path, ())
            ):
                reasons.add("handler_candidate")
            content_hash = text_chunk.content_hash(file_path)
            chunks.append(
                {
                    "chunk_id": "chunk:" + content_hash,
                    "file_path": file_path,
                    "start_line": text_chunk.start_line,
                    "end_line": text_chunk.end_line,
                    "language": language_for_path(file_path),
                    "chunk_text": text_chunk.chunk_text,
                    "content_hash": content_hash,
                    "route_ids": route_ids,
                    "journey_ids": journey_ids,
                    "event_names": event_names,
                    "reasons": sorted(reasons),
                }
            )
        if truncated_chunks:
            break

    chunks.sort(key=lambda row: (row["file_path"], row["start_line"]))
    return chunks, {
        "truncated_files": truncated_files,
        "truncated_chunks": truncated_chunks,
    }


# --- manifest / git ------------------------------------------------------


def _git_metadata(repo_root: Path) -> dict[str, Any]:
    def git(*args: str) -> str | None:
        try:
            completed = subprocess.run(
                ["git", "-C", str(repo_root), *args],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return None
        if completed.returncode != 0:
            return None
        return completed.stdout

    branch = git("rev-parse", "--abbrev-ref", "HEAD")
    branch = branch.strip() if branch else None
    if branch == "HEAD":
        branch = None
    commit = git("rev-parse", "HEAD")
    commit = commit.strip() if commit else None
    status = git("status", "--porcelain", "--untracked-files=no")
    dirty = bool(status.strip()) if status is not None else False
    return {"branch": branch, "commit": commit, "dirty": dirty}


def _build_manifest(
    repo_root: Path,
    context: AnalysisContext,
    config: _EncoderConfig,
    routes: Sequence[Mapping[str, Any]],
    journeys: Sequence[Mapping[str, Any]],
    mappings: Sequence[Mapping[str, Any]],
    chunks: Sequence[Mapping[str, Any]],
    embeddings: Sequence[Mapping[str, Any]],
    *,
    dimension: int,
    max_files: int,
    max_scan_file_bytes: int,
    max_chunks: int,
    chunk_tokens: int,
    overlap_tokens: int,
    truncation: Mapping[str, bool],
    generated_at: str | None,
    warnings: list[str],
) -> dict[str, Any]:
    payloads = {
        "routes.jsonl": routes,
        "journeys.jsonl": journeys,
        "mappings.jsonl": mappings,
        "chunks.jsonl": chunks,
        "embeddings.jsonl": embeddings,
    }
    outputs = {}
    hashes = {}
    for filename in OUTPUT_FILES:
        data = _jsonl_bytes(payloads[filename])
        digest = hashlib.sha256(data).hexdigest()
        hashes[filename] = digest
        outputs[filename] = {"count": len(payloads[filename]), "sha256": digest}

    bundle_payload = "\n".join(
        f"{filename}\0{hashes[filename]}" for filename in OUTPUT_FILES
    )
    bundle_id = "sha256:" + hashlib.sha256(
        bundle_payload.encode("utf-8")
    ).hexdigest()

    projects = []
    seen_projects: set[tuple[str, str]] = set()
    for detection in context.projects:
        root = _project_rel(repo_root, _detection_dir(repo_root, detection))
        key = (root, detection.framework)
        if key in seen_projects:
            continue
        seen_projects.add(key)
        projects.append({"root": root, "framework": detection.framework})
    projects.sort(key=lambda item: (item["root"], item["framework"]))

    git = _git_metadata(repo_root)
    timestamp = generated_at or datetime.now(timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    return {
        "schema_version": SCHEMA_VERSION,
        "bundle_id": bundle_id,
        "generated_at": timestamp,
        "rhumb_version": __version__,
        "repo": {
            "root": ".",
            "name": repo_root.name or None,
            "branch": git["branch"],
            "commit": git["commit"],
            "dirty": git["dirty"],
        },
        "projects": projects,
        "embedding": {
            "required": True,
            "provider": config.provider,
            "model": config.model,
            "model_revision": config.revision,
            "dimension": dimension,
            "normalized": True,
            "distance_metric": "cosine",
            "input": "chunk_text",
            "chunker": "rhumb.token_window.v1",
            "chunk_tokens": chunk_tokens,
            "chunk_overlap_tokens": overlap_tokens,
        },
        "outputs": outputs,
        "limits": {
            "max_files": max_files,
            "max_scan_file_bytes": max_scan_file_bytes,
            "max_chunks": max_chunks,
            "truncated_files": bool(truncation.get("truncated_files", False)),
            "truncated_chunks": bool(truncation.get("truncated_chunks", False)),
        },
        "complete": True,
        "warnings": sorted(set(warnings)),
    }


# --- serialization / validation / atomic publish -------------------------


def _jsonl_bytes(rows: Sequence[Mapping[str, Any]]) -> bytes:
    if not rows:
        return b""
    text = "".join(
        json.dumps(
            row,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
        + "\n"
        for row in rows
    )
    return text.encode("utf-8")


def _manifest_bytes(manifest: Mapping[str, Any]) -> bytes:
    return (
        json.dumps(
            manifest,
            indent=2,
            sort_keys=True,
            ensure_ascii=False,
            allow_nan=False,
        )
        + "\n"
    ).encode("utf-8")


def _validate_bundle(
    directory: Path,
    files: Mapping[str, Sequence[Mapping[str, Any]]],
    manifest: Mapping[str, Any],
) -> None:
    if manifest.get("schema_version") != SCHEMA_VERSION:
        raise BundleError("manifest schema_version is wrong")
    if manifest.get("complete") is not True:
        raise BundleError("manifest is not complete")
    if manifest.get("embedding", {}).get("required") is not True:
        raise BundleError("manifest embedding.required must be true")
    dimension = int(manifest["embedding"]["dimension"])
    model = manifest["embedding"]["model"]
    if dimension <= 0:
        raise BundleError("manifest embedding dimension must be positive")

    hashes = {}
    for filename in OUTPUT_FILES:
        expected = _jsonl_bytes(files[filename])
        path = directory / filename
        actual = path.read_bytes()
        if actual != expected:
            raise BundleError(f"{filename} written bytes do not match serialized rows")
        if not actual.endswith(b"\n") and actual:
            raise BundleError(f"{filename} is not newline terminated")
        digest = hashlib.sha256(actual).hexdigest()
        hashes[filename] = digest
        spec = manifest["outputs"][filename]
        if spec["count"] != len(files[filename]) or spec["sha256"] != digest:
            raise BundleError(f"manifest output entry mismatch for {filename}")
        rows = [
            json.loads(line)
            for line in actual.decode("utf-8").splitlines()
            if line
        ]
        if len(rows) != len(files[filename]):
            raise BundleError(f"{filename} row count mismatch")

    bundle_payload = "\n".join(
        f"{filename}\0{hashes[filename]}" for filename in OUTPUT_FILES
    )
    expected_id = "sha256:" + hashlib.sha256(
        bundle_payload.encode("utf-8")
    ).hexdigest()
    if manifest["bundle_id"] != expected_id:
        raise BundleError("bundle_id does not match output hashes")

    routes = files["routes.jsonl"]
    if len({row["route_id"] for row in routes}) != len(routes):
        raise BundleError("routes contain duplicate route_id values")
    if routes != sorted(
        routes, key=lambda row: (row["path"], row["project_root"])
    ):
        raise BundleError("routes are not sorted by (path, project_root)")

    journeys = files["journeys.jsonl"]
    if journeys != sorted(
        journeys, key=lambda row: (row["end_route"], row["project_root"])
    ):
        raise BundleError("journeys are not sorted by (end_route, project_root)")

    chunks = files["chunks.jsonl"]
    embeddings = files["embeddings.jsonl"]
    if len(chunks) != len(embeddings):
        raise BundleError("chunk and embedding counts differ")
    if any(
        (chunks[i]["file_path"], chunks[i]["start_line"])
        > (chunks[i + 1]["file_path"], chunks[i + 1]["start_line"])
        for i in range(len(chunks) - 1)
    ):
        raise BundleError("chunks are not sorted by (file_path, start_line)")
    for chunk, embedding in zip(chunks, embeddings):
        if embedding["chunk_id"] != chunk["chunk_id"]:
            raise BundleError("embedding chunk_id order mismatch")
        if embedding["content_hash"] != chunk["content_hash"]:
            raise BundleError("embedding content_hash mismatch")
        if embedding["embedding_model"] != model:
            raise BundleError("embedding_model mismatch")
        if embedding["embedding_dim"] != dimension:
            raise BundleError("embedding_dim mismatch")
        vector = embedding["embedding"]
        if len(vector) != dimension:
            raise BundleError("embedding vector length mismatch")
        if any(
            not isinstance(value, (int, float)) or not math.isfinite(value)
            for value in vector
        ):
            raise BundleError("embedding contains non-finite values")
        norm = math.sqrt(sum(float(value) ** 2 for value in vector))
        if abs(norm - 1.0) > 1e-3:
            raise BundleError("embedding vector is not L2-normalized")
        expected_hash = hashlib.sha256(
            f"{chunk['file_path']}:{chunk['start_line']}:{chunk['end_line']}\n"
            f"{chunk['chunk_text']}".encode("utf-8")
        ).hexdigest()
        if chunk["content_hash"] != expected_hash:
            raise BundleError("chunk content_hash mismatch")
        if chunk["chunk_id"] != "chunk:" + expected_hash:
            raise BundleError("chunk_id mismatch")


def _publish_atomically(
    output_dir: Path,
    files: Mapping[str, Sequence[Mapping[str, Any]]],
    manifest: Mapping[str, Any],
) -> None:
    output = output_dir.resolve()
    parent = output.parent
    parent.mkdir(parents=True, exist_ok=True)
    temp = Path(tempfile.mkdtemp(prefix=f".{output.name}.tmp-", dir=parent))
    backup: Path | None = None
    try:
        for filename in OUTPUT_FILES:
            (temp / filename).write_bytes(_jsonl_bytes(files[filename]))
        (temp / "manifest.json").write_bytes(_manifest_bytes(manifest))
        _validate_bundle(temp, files, manifest)

        if output.exists() or output.is_symlink():
            backup = parent / f".{output.name}.bak-{uuid.uuid4().hex}"
            os.replace(output, backup)
        try:
            os.replace(temp, output)
        except Exception:
            if backup is not None and backup.exists() and not output.exists():
                os.replace(backup, output)
                backup = None
            raise
        if backup is not None:
            if backup.is_dir() and not backup.is_symlink():
                shutil.rmtree(backup)
            else:
                backup.unlink(missing_ok=True)
            backup = None
    finally:
        if temp.exists():
            shutil.rmtree(temp, ignore_errors=True)
        if backup is not None and backup.exists() and not output.exists():
            try:
                os.replace(backup, output)
            except OSError:
                pass
