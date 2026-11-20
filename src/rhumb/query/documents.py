"""Documents for hybrid retrieval (Wave 3).

A document is *metadata*: route names, event names, file paths, symbols, imports,
gap messages. Source text is never indexed or cached. One document kind maps to
one result kind, so a locate hit is explainable without a second data model.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterable, Mapping, Sequence

from rhumb.events import EventScan, link_events
from rhumb.framework import project_root_for_file, resolve_project_dir
from rhumb.journeys.parse_js import extract_imports, extract_symbols, parse_js_ts
from rhumb.journeys.route_files import page_file_for_route
from rhumb.query import envelope as env

if TYPE_CHECKING:  # pragma: no cover - typing only
    from rhumb.query.corpus import Corpus
    from rhumb.query.funnels import Caps

#: Result/document kinds available in this build. ``journey`` is deliberately not
#: one of them: a journey document duplicates a route document's paths, and path
#: enumeration is already attached to route/event results where it is needed.
DOCUMENT_KINDS: tuple[str, ...] = ("framework", "route", "event", "file", "gap")

MAX_FILE_BYTES = 512 * 1024
MAX_DOCUMENTS_PER_PROJECT = 5000
_SKIP_FILENAMES = {
    # `package.json` already yields a framework document; indexing it again as a
    # source file doubles every project's framework signal.
    "package.json",
    "package-lock.json",
    "yarn.lock",
    "pnpm-lock.yaml",
    "bun.lockb",
}
_MINIFIED_SUFFIXES = (".min.js", ".min.mjs", ".min.cjs")


@dataclass(frozen=True)
class Document:
    doc_id: str
    kind: str
    title: str
    text: str
    project_root: str
    source_file: str
    source_line: int
    payload: dict[str, Any]
    confidence: str = "high"
    analyzer: str = env.ANALYZER_DOCUMENT_BUILDER
    method: str = "file_document"

    def to_dict(self) -> dict[str, Any]:
        return {
            "doc_id": self.doc_id,
            "kind": self.kind,
            "title": self.title,
            "text": self.text,
            "project_root": self.project_root,
            "source_file": self.source_file,
            "source_line": self.source_line,
            "payload": self.payload,
            "confidence": self.confidence,
            "analyzer": self.analyzer,
            "method": self.method,
        }

    @classmethod
    def from_dict(cls, row: Mapping[str, Any]) -> "Document":
        return cls(
            doc_id=str(row["doc_id"]),
            kind=str(row["kind"]),
            title=str(row["title"]),
            text=str(row["text"]),
            project_root=str(row["project_root"]),
            source_file=str(row["source_file"]),
            source_line=int(row["source_line"]),
            payload=dict(row["payload"]),
            confidence=str(row.get("confidence", "high")),
            analyzer=str(row.get("analyzer", env.ANALYZER_DOCUMENT_BUILDER)),
            method=str(row.get("method", "file_document")),
        )


@dataclass(frozen=True)
class DocumentSet:
    documents: tuple[Document, ...]
    truncated: bool
    stats: Mapping[str, dict[str, Any]]


def build_documents(
    corpus: "Corpus",
    *,
    kinds: Sequence[str] | None,
    caps: "Caps",
    event_scan: EventScan | None = None,
    project_roots: set[str] | None = None,
) -> DocumentSet:
    """Build every requested document kind for every project, deterministically."""
    wanted = set(kinds or DOCUMENT_KINDS)
    scan = event_scan if event_scan is not None else corpus.event_scan
    links: Mapping[tuple[Path, str], tuple[Any, ...]] = {}
    if scan is not None:
        for graph in corpus.graphs:
            links.update(link_events(_index_for(scan, graph.project_root), graph))

    documents: list[Document] = []
    stats: dict[str, dict[str, Any]] = {}
    for graph in corpus.graphs:
        root = env.project_root_for(graph.project_root, corpus.scan_root)
        if project_roots is not None and root not in project_roots:
            continue
        detection = _detection_for(corpus, graph.project_root)
        project_docs: list[Document] = []

        if "framework" in wanted:
            project_docs.append(_framework_document(graph, root, detection))

        event_names_by_route: dict[str, list[str]] = {}
        if scan is not None:
            for (event_root, name), event_links in sorted(links.items(), key=str):
                if event_root != graph.project_root:
                    continue
                for link in event_links:
                    event_names_by_route.setdefault(link.route, []).append(name)

        if "route" in wanted:
            for route in graph.routes:
                project_docs.append(
                    _route_document(
                        route,
                        root,
                        graph.project_root,
                        event_names_by_route.get(route.url_path, ()),
                    )
                )

        if "event" in wanted and scan is not None:
            index = _index_for(scan, graph.project_root)
            project_docs.extend(_event_documents(index, graph, root, links))

        if "gap" in wanted:
            for gap in graph.gaps:
                project_docs.append(_gap_document(gap, root))

        if "file" in wanted:
            project_docs.extend(_file_documents(corpus, graph.project_root, root))

        project_docs.sort(key=lambda document: document.doc_id)
        truncated = len(project_docs) > MAX_DOCUMENTS_PER_PROJECT
        kept = project_docs[:MAX_DOCUMENTS_PER_PROJECT]
        documents.extend(kept)
        stats[root] = {
            "document_count": len(kept),
            "documents_truncated": truncated,
        }

    documents.sort(key=lambda document: document.doc_id)
    return DocumentSet(
        documents=tuple(documents),
        truncated=any(item["documents_truncated"] for item in stats.values()),
        stats=stats,
    )


def _detection_for(corpus: "Corpus", project_root: Path) -> Any:
    target = project_root.resolve()
    for detection in corpus.context.projects:
        if resolve_project_dir(corpus.scan_root, detection.root).resolve() == target:
            return detection
    return None


def _index_for(scan: EventScan, project_root: Path) -> Any:
    for index in scan.indexes:
        if index.project_root.resolve() == project_root.resolve():
            return index
    from rhumb.events import EventIndex

    return EventIndex(project_root=project_root)


def _framework_document(graph: Any, root: str, detection: Any) -> Document:
    framework = graph.framework
    routing_style = getattr(detection, "routing_style", "") or ""
    signals = tuple(getattr(detection, "signals", ()) or ())
    confidence = getattr(detection, "confidence", "medium") or "medium"
    package_name = getattr(detection, "package_name", None)
    text = " ".join(
        part
        for part in (framework, routing_style, root, *signals)
        if part
    )
    return Document(
        doc_id=f"framework:{root}",
        kind="framework",
        title=framework,
        text=text,
        project_root=root,
        source_file="package.json",
        source_line=1,
        payload={
            "framework": framework,
            "routing_style": routing_style,
            "confidence": confidence,
            "signals": list(signals),
            "root": root,
            "package_name": package_name,
            "match": None,
        },
        confidence=confidence,
        method="framework_detection",
    )


def _route_document(
    route: Any,
    root: str,
    project_dir: Path,
    event_names: Iterable[str],
) -> Document:
    page_file, _ = page_file_for_route(route, project_dir)
    names = tuple(sorted(set(event_names)))
    text = " ".join(
        part
        for part in (
            route.url_path,
            route.component or "",
            page_file or "",
            route.layout or "",
            " ".join(names),
        )
        if part
    )
    return Document(
        doc_id=f"route:{root}:{route.url_path}",
        kind="route",
        title=route.url_path,
        text=text,
        project_root=root,
        source_file=route.source_file,
        source_line=route.source_line,
        payload={
            "route": route.url_path,
            "component": route.component,
            "page_file": page_file,
            "layout": route.layout,
            "confidence": route.confidence.value,
            "source_file": route.source_file,
            "source_line": route.source_line,
            "linked_events": list(names),
            "match": None,
        },
        confidence=route.confidence.value,
        analyzer=env.ANALYZER_JOURNEY_GRAPH,
        method="route_definition",
    )


def _event_documents(
    index: Any,
    graph: Any,
    root: str,
    links: Mapping[tuple[Path, str], tuple[Any, ...]],
) -> list[Document]:
    by_name: dict[str, list[Any]] = {}
    for record in index.records:
        by_name.setdefault(record.name, []).append(record)

    documents: list[Document] = []
    for name in sorted(by_name):
        records = sorted(by_name[name], key=lambda item: (item.source_file, item.source_line))
        first = records[0]
        linked = links.get((graph.project_root, name), ())
        routes = sorted({link.route for link in linked})
        text = " ".join(
            part
            for part in (
                name,
                first.callee,
                first.source_file,
                " ".join(routes),
            )
            if part
        )
        documents.append(
            Document(
                doc_id=f"event:{root}:{name}",
                kind="event",
                title=name,
                text=text,
                project_root=root,
                source_file=first.source_file,
                source_line=first.source_line,
                payload={
                    "name": name,
                    "callee": first.callee,
                    "detector": first.detector,
                    "source_file": first.source_file,
                    "source_line": first.source_line,
                    "call_sites": [
                        {
                            "source_file": record.source_file,
                            "source_line": record.source_line,
                            "callee": record.callee,
                            "detector": record.detector,
                        }
                        for record in records
                    ],
                    "links": [
                        {
                            "route": link.route,
                            "method": link.method,
                            "confidence": link.confidence.value,
                        }
                        for link in linked
                    ],
                    "linked_routes": routes,
                    "match": None,
                },
                confidence=first.confidence.value,
                analyzer=env.ANALYZER_EVENT_GRAPH,
                method=f"event_capture:{first.detector}",
            )
        )
    return documents


def _gap_document(gap: Any, root: str) -> Document:
    text = " ".join(part for part in (gap.message, gap.source_file or "") if part)
    return Document(
        doc_id=(
            f"gap:{root}:{gap.source_file or '-'}:{gap.source_line or 0}:"
            f"{_short_hash(gap.message)}"
        ),
        kind="gap",
        title=gap.message,
        text=text,
        project_root=root,
        source_file=gap.source_file or "package.json",
        source_line=gap.source_line or 1,
        payload={
            "message": gap.message,
            "source_file": gap.source_file,
            "source_line": gap.source_line,
            "confidence": gap.confidence.value,
            "match": None,
        },
        confidence=gap.confidence.value,
        method="gap_record",
    )


def _file_documents(corpus: "Corpus", project_dir: Path, root: str) -> list[Document]:
    documents: list[Document] = []
    for raw in corpus.context.corpus.get("files", {}).get("code", ()):
        path = Path(raw)
        owner = project_root_for_file(corpus.scan_root, corpus.context.projects, path)
        if owner is None or owner.resolve() != project_dir.resolve():
            continue
        if path.name in _SKIP_FILENAMES or path.name.endswith(_MINIFIED_SUFFIXES):
            continue
        try:
            size = path.stat().st_size
        except OSError:
            continue
        if size > MAX_FILE_BYTES:
            continue
        relative = path.resolve().relative_to(project_dir.resolve()).as_posix()
        symbols: tuple[str, ...] = ()
        imports: dict[str, str] = {}
        confidence = "high"
        if path.suffix.lower() in {".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"}:
            parsed = parse_js_ts(path)
            if parsed.ok:
                symbols = extract_symbols(parsed)
                imports = extract_imports(parsed)
            else:
                confidence = "medium"
        else:
            confidence = "medium"
        text = " ".join(
            part
            for part in (
                relative,
                # Declaration words make "constants"/"exports" queries land on
                # the file that actually declares them; still metadata, not source.
                "const export" if path.suffix.lower() in {".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"} else "",
                *symbols,
                *sorted(set(imports.values())),
            )
            if part
        )
        documents.append(
            Document(
                doc_id=f"file:{root}:{relative}",
                kind="file",
                title=relative,
                text=text,
                project_root=root,
                source_file=relative,
                source_line=1,
                payload={
                    "path": relative,
                    "symbols": list(symbols),
                    "imports": [imports[name] for name in sorted(imports)],
                    "match": None,
                },
                confidence=confidence,
                method="file_document",
            )
        )
    return documents


def _short_hash(value: str) -> str:
    import hashlib

    return hashlib.sha1(value.encode("utf-8")).hexdigest()[:12]

