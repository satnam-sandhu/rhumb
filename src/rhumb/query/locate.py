"""Locate orchestration and retrieval-backed funnel targeting (Wave 3).

One pipeline builds a per-project document cache, a hybrid index, and the
gated top-k. Locate shapes results; funnel targeting reuses the same pipeline and
then hands the resolved target to the single path assembler in ``funnels``.
"""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

from rhumb._version import __version__
from rhumb.events import link_events
from rhumb.journeys.paths import build_graph_index
from rhumb.query import cache as cache_mod
from rhumb.query import corpus as corpus_mod
from rhumb.query import coverage
from rhumb.query import documents as docs_mod
from rhumb.query import envelope as env
from rhumb.query import resolution
from rhumb.query.index import Hit, HybridIndex, effective_min_relevance
from rhumb.query.model import (
    Encoder,
    EncoderInfo,
    ModelNotInstalled,
    ModelUnavailable,
    NOTE_DISABLED,
    NOTE_EXTRA_MISSING,
    NOTE_WEIGHTS_MISSING,
    load_encoder,
    model2vec_installed,
)

# Private funnel helpers are imported deliberately: there is exactly one entry
# planner and one path assembler, and locate must not fork either.
from rhumb.query.funnels import (
    Caps,
    _ProjectModel,
    _entry_plan,
    _funnel_for_route,
    _gaps_for,
    _unresolved_for,
)


#: Built indexes are expensive (~0.4 s / 500 docs) and a local MCP server asks
#: repeatedly. One entry is enough for one repo; every key component invalidates
#: it on change. Bypassed for cache=False / rebuild_index=True.
_INDEX_CACHE: "OrderedDict[tuple[Any, ...], tuple[docs_mod.DocumentSet, HybridIndex]]" = (
    OrderedDict()
)
_INDEX_CACHE_MAX = 1


def _index_cache_key(
    corpus: corpus_mod.Corpus,
    manifests: dict[str, tuple[Path, list[Path], dict[str, Any]]],
    model_payload: dict[str, str] | None,
    event_calls: Sequence[str],
) -> tuple[Any, ...]:
    return (
        str(corpus.scan_root.resolve()),
        tuple(sorted((root, item[2]["hash"]) for root, item in manifests.items())),
        tuple(sorted((model_payload or {}).items())),
        cache_mod.BUILDER_VERSION,
        tuple(sorted(event_calls)),
    )


@dataclass
class RetrievalRun:
    corpus: corpus_mod.Corpus
    documents: tuple[docs_mod.Document, ...]
    document_set: docs_mod.DocumentSet
    index: HybridIndex
    encoder: Encoder | None
    encoder_info: EncoderInfo | None
    backend: str
    models: tuple[_ProjectModel, ...]
    diagnostics: dict[str, Any] = field(default_factory=dict)
    #: Why retrieval ran lexical-only, if it did; ``None`` means vectors ran.
    vector_note: str | None = None


def run_retrieval(
    path: str | Path,
    query: str | None,
    *,
    kinds: Sequence[str] | None = None,
    min_relevance: float | None = None,
    top_k: int = 5,
    per_kind: bool = False,
    model: str | None = None,
    offline: bool = False,
    require_vectors: bool = False,
    vectors: bool = True,
    cache: bool = True,
    rebuild_index: bool = False,
    scope: str = "default",
    from_route: str | None = None,
    caps: Caps | None = None,
    event_calls: Sequence[str] = (),
    prepared: corpus_mod.Corpus | None = None,
    diagnostics: dict[str, Any] | None = None,
) -> tuple[RetrievalRun, list[Hit]]:
    """Build the index and return the gated hits for ``query``."""
    caps = caps or Caps()
    corpus = prepared or corpus_mod.build(
        path, need_events=True, event_calls=event_calls
    )
    sink = diagnostics if diagnostics is not None else {}

    encoder: Encoder | None = None
    info: EncoderInfo | None = None
    vector_note: str | None = None
    if not vectors:
        if require_vectors:
            raise ValueError("vectors=False cannot be combined with require_vectors")
        vector_note = NOTE_DISABLED
    elif model2vec_installed():
        try:
            if model:
                encoder, info = load_encoder(model, offline=offline)
            else:
                encoder, info = load_encoder(offline=offline)
        except ModelUnavailable as exc:
            # Weights are a provisioning problem, not a code defect: degrade to
            # lexical with a loud warning unless the caller demanded vectors.
            # Falling back silently would hide that the requested backend did not
            # run; erroring would make an offline laptop unable to ask questions.
            if require_vectors:
                raise ValueError(str(exc)) from exc
            sink["vector_warning"] = str(exc)
            vector_note = (
                NOTE_EXTRA_MISSING
                if isinstance(exc, ModelNotInstalled)
                else NOTE_WEIGHTS_MISSING
            )
    elif require_vectors:
        raise ValueError(
            "model2vec is not installed; reinstall rhumb (or drop --require-vectors)"
        )
    else:
        sink["vector_warning"] = (
            "model2vec is not installed; falling back to lexical retrieval"
        )
        vector_note = NOTE_EXTRA_MISSING
    backend = env.BACKEND_MODEL2VEC if encoder is not None else env.BACKEND_LEXICAL
    model_payload = info.payload() if info is not None else None

    manifests = _manifests(corpus)
    index_key = _index_cache_key(corpus, manifests, model_payload, event_calls)
    lru_allowed = cache and not rebuild_index and cache_mod.stat_cache_enabled()
    cached_index = _INDEX_CACHE.get(index_key) if lru_allowed else None
    if cached_index is not None:
        _INDEX_CACHE.move_to_end(index_key)
        document_set, index = cached_index
        vectors = None
        sink["index_cache"] = "hit"
    else:
        document_set = _load_or_build_documents(
            corpus,
            encoder=encoder,
            event_calls=event_calls,
            manifests=manifests,
            cache_enabled=cache,
            rebuild=rebuild_index,
            sink=sink,
        )
        vectors = _document_vectors(
            document_set,
            corpus=corpus,
            manifests=manifests,
            event_calls=event_calls,
            encoder=encoder,
            info=info,
            cache_enabled=cache,
            rebuild=rebuild_index,
            sink=sink,
        )
        index = HybridIndex(
            document_set.documents,
            encoder=encoder if vectors is not None else None,
            vectors=vectors,
        )
        sink["index_cache"] = "bypass" if not lru_allowed else "miss"
        if lru_allowed:
            _INDEX_CACHE[index_key] = (document_set, index)
            _INDEX_CACHE.move_to_end(index_key)
            while len(_INDEX_CACHE) > _INDEX_CACHE_MAX:
                _INDEX_CACHE.popitem(last=False)
    models = tuple(
        _ProjectModel(
            graph=graph,
            root=env.project_root_for(graph.project_root, corpus.scan_root),
            index=build_graph_index(graph),
            routes_by_path={route.url_path: route for route in graph.routes},
        )
        for graph in corpus.graphs
    )
    sink.update(
        {
            "backend": backend,
            "model": model_payload,
            "document_count": len(document_set.documents),
            "documents_truncated": document_set.truncated,
            "vectors": index.vector_available,
            "vector_note": vector_note,
            "event_scan_complete": corpus.event_scan.complete if corpus.event_scan else True,
            "cache_enabled": cache,
        }
    )

    query_vector = None
    if encoder is not None and index.vector_available and query:
        from rhumb.query.text import search_text

        query_vector = index.encode_query(encoder, search_text(query))
    hits = (
        index.search(
            query,
            kinds=kinds,
            min_relevance=min_relevance,
            top_k=top_k,
            per_kind=per_kind,
            q_vector=query_vector,
        )
        if query
        else []
    )
    sink["hits"] = [
        {
            "id": hit.document.doc_id,
            "kind": hit.document.kind,
            "score": hit.score,
            "relevance": hit.relevance,
            "lexical_rank": hit.lexical_rank,
            "vector_rank": hit.vector_rank,
        }
        for hit in hits
    ]
    return (
        RetrievalRun(
            corpus=corpus,
            documents=document_set.documents,
            document_set=document_set,
            index=index,
            encoder=encoder,
            encoder_info=info,
            backend=backend,
            models=models,
            diagnostics=sink,
            vector_note=vector_note,
        ),
        hits,
    )


def query_locate(
    path: str | Path,
    query: str | None,
    *,
    top_k: int = 5,
    per_kind: bool = False,
    kinds: Sequence[str] | None = None,
    min_relevance: float | None = None,
    model: str | None = None,
    offline: bool = False,
    require_vectors: bool = False,
    vectors: bool = True,
    cache: bool = True,
    rebuild_index: bool = False,
    scope: str = "default",
    from_route: str | None = None,
    max_depth: int = 5,
    max_paths_per_entry: int = 40,
    max_paths_total: int = 200,
    max_entries: int = 50,
    event_calls: Sequence[str] = (),
    diagnostics: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if not query or not query.strip():
        raise ValueError("locate needs query text: pass --query TEXT")
    _validate(
        top_k=top_k,
        kinds=kinds,
        min_relevance=min_relevance,
        scope=scope,
        from_route=from_route,
    )
    caps = Caps(
        top_k=top_k,
        max_depth=max_depth,
        max_paths_per_entry=max_paths_per_entry,
        max_paths_total=max_paths_total,
        max_entries=max_entries,
    )
    run, hits = run_retrieval(
        path,
        query,
        kinds=kinds,
        min_relevance=min_relevance,
        top_k=top_k,
        per_kind=per_kind,
        model=model,
        offline=offline,
        require_vectors=require_vectors,
        vectors=vectors,
        cache=cache,
        rebuild_index=rebuild_index,
        scope=scope,
        from_route=from_route,
        caps=caps,
        event_calls=event_calls,
        diagnostics=diagnostics,
    )
    scan = run.corpus.event_scan
    plans = [
        _entry_plan(model, scope, from_route, caps.max_entries) for model in run.models
    ]
    plan_by_root = {model.root: plan for model, plan in zip(run.models, plans)}
    model_by_root = {model.root: model for model in run.models}
    unresolved: list[dict[str, Any]] = []

    if scan is not None:
        coverage.coverage_rows(
            scan,
            unresolved,
            {
                env.project_root_for(index.project_root, run.corpus.scan_root): model.root
                for index in scan.indexes
                for model in run.models
                if model.graph.project_root.resolve() == index.project_root.resolve()
            },
        )
    coverage.document_truncation_rows(run.document_set.stats, unresolved)
    if run.encoder is None:
        unresolved.append(
            env.unresolved_row(
                kind="semantic_search_limited",
                project_root=None,
                message=(
                    "vectors are unavailable, so this is a lexical-only search; "
                    "synonyms may be missed"
                ),
            )
        )

    results: list[dict[str, Any]] = []
    journey_used = False
    for hit in hits:
        model = model_by_root.get(hit.document.project_root)
        if model is None:
            continue
        plan = plan_by_root[model.root]
        result = _hit_result(
            hit,
            run=run,
            model=model,
            plan=plan,
            caps=caps,
            unresolved=unresolved,
        )
        if result is None:
            continue
        if result["kind"] in {"route", "event"}:
            journey_used = True
        results.append(result)

    if not results:
        complete = _search_complete(run)
        unresolved.append(
            env.unresolved_row(
                kind="no_results" if complete else "no_results_incomplete",
                project_root=None,
                message=(
                    "no document passed the relevance gate"
                    if complete
                    else "no document passed the relevance gate, and the search "
                    "was not complete; absence is unproven"
                ),
            )
        )

    effective_kinds = list(kinds) if kinds is not None else list(docs_mod.DOCUMENT_KINDS)
    filters = env.filters_payload(
        scope=scope,
        from_route=from_route,
        top_k=top_k,
        max_depth=max_depth,
        max_paths_per_entry=max_paths_per_entry,
        max_paths_total=max_paths_total,
        max_entries=max_entries,
        event_calls=event_calls,
        kinds=effective_kinds,
        per_kind=per_kind,
        min_relevance=effective_min_relevance(
            effective_kinds,
            override=min_relevance,
            vector_available=run.encoder is not None,
        ),
    )
    projects = [
        env.project_block(
            framework=model.graph.framework,
            root=model.root,
            entries_considered=plan.considered,
            total_entries=plan.total,
            entry_routes=plan.routes,
            truncated=plan.truncated,
            document_count=run.document_set.stats.get(model.root, {}).get("document_count", 0),
            documents_truncated=run.document_set.stats.get(model.root, {}).get(
                "documents_truncated", False
            ),
        )
        for model, plan in zip(run.models, plans)
    ]
    gaps = [
        {"project_root": model.root, **row}
        for model in run.models
        for row in _gaps_for(model.graph)
    ]

    return env.envelope(
        query=query,
        intent="locate",
        intent_confidence=1.0,
        backend=run.backend,
        model=run.encoder_info.payload() if run.encoder_info else None,
        semantic_search=(
            "used",
            "model2vec+lexical"
            if run.encoder is not None
            else env.lexical_reason(run.vector_note),
        ),
        filters=filters,
        projects=projects,
        answer_payload=env.locate_answer(
            query_kinds=effective_kinds,
            top_k=top_k,
            per_kind=per_kind,
            result_count=len(results),
            truncated=any(project.get("documents_truncated") for project in projects),
        ),
        results=results,
        unresolved=unresolved,
        gaps=gaps,
        journey_graph_status="used" if journey_used else "skipped",
        journey_graph_reason=(
            None if journey_used else "no route or event result to attach funnels to"
        ),
        event_graph_status="used" if run.corpus.event_scan is not None else "skipped",
        event_graph_reason=(
            None if run.corpus.event_scan is not None else "no event scan in this query"
        ),
    )


def warm_retrieval(
    path: str | Path | None = None,
    *,
    model: str | None = None,
    offline: bool = False,
    event_calls: Sequence[str] = (),
    diagnostics: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Provision the encoder, and optionally one project's document/vector cache.

    This is the explicit download path behind ``rhumb --warmup``. It never falls
    back: a provisioning failure is an error, not a quiet lexical answer. Passing
    ``path`` also builds that project's documents and document vectors, so the
    first real query is a cache hit instead of a first-run cost.
    """
    sink = diagnostics if diagnostics is not None else {}
    _, info = (
        load_encoder(model, offline=offline)
        if model
        else load_encoder(offline=offline)
    )
    payload: dict[str, Any] = {
        "status": "ready",
        "model": info.payload(),
        "vectors": True,
        "documents": None,
        "projects": [],
    }
    if path is not None:
        run, _ = run_retrieval(
            path,
            None,
            model=model,
            offline=offline,
            require_vectors=True,
            event_calls=event_calls,
            diagnostics=sink,
        )
        payload["documents"] = len(run.documents)
        payload["projects"] = [item.root for item in run.models]
    return payload


def retrieve_for_funnel(
    path: str | Path,
    query: str,
    *,
    kinds: Sequence[str] | None = None,
    min_relevance: float | None = None,
    model: str | None = None,
    offline: bool = False,
    require_vectors: bool = False,
    vectors: bool = True,
    cache: bool = True,
    rebuild_index: bool = False,
    caps: Caps,
    event_calls: Sequence[str] = (),
    prepared: corpus_mod.Corpus | None = None,
    diagnostics: dict[str, Any] | None = None,
) -> tuple[RetrievalRun, resolution.RetrievalResolution]:
    """Rank route/event documents and reduce them to one subject per project."""
    allowed = list(kinds) if kinds is not None else list(resolution.RULE_KINDS)
    run, hits = run_retrieval(
        path,
        query,
        kinds=allowed,
        min_relevance=min_relevance,
        top_k=20,
        model=model,
        offline=offline,
        require_vectors=require_vectors,
        vectors=vectors,
        cache=cache,
        rebuild_index=rebuild_index,
        caps=caps,
        event_calls=event_calls,
        prepared=prepared,
        diagnostics=diagnostics,
    )
    hint = None if kinds is not None else resolution.kind_hint(query)
    return run, resolution.resolve_retrieval(hits, kinds=allowed, hint=hint)


def funnel_miss_envelope(
    *,
    run: RetrievalRun,
    resolved: resolution.RetrievalResolution,
    query: str,
    scope: str,
    from_route: str | None,
    caps: Caps,
    kinds: Sequence[str] | None,
    event_calls: Sequence[str],
) -> dict[str, Any]:
    """A retrieval miss is an envelope, never an exception."""
    unresolved: list[dict[str, Any]] = []
    scan = run.corpus.event_scan
    if scan is not None:
        coverage.coverage_rows(
            scan,
            unresolved,
            {
                env.project_root_for(index.project_root, run.corpus.scan_root): model.root
                for index in scan.indexes
                for model in run.models
                if model.graph.project_root.resolve() == index.project_root.resolve()
            },
        )
    coverage.document_truncation_rows(run.document_set.stats, unresolved)
    if run.encoder is None:
        unresolved.append(
            env.unresolved_row(
                kind="semantic_search_limited",
                project_root=None,
                message=(
                    "vectors are unavailable, so this is a lexical-only search; "
                    "synonyms may be missed"
                ),
            )
        )
    for project, candidates in resolved.ambiguous:
        unresolved.append(
            env.unresolved_row(
                kind="ambiguous_target",
                project_root=project,
                message=(
                    "retrieval found several targets in this project; "
                    "narrow with --kind, --event, or --target"
                ),
                candidates=candidates,
            )
        )
    for project in resolved.unmet_hint:
        unresolved.append(
            env.unresolved_row(
                kind="kind_hint_unmet",
                project_root=project,
                message=(
                    "the query names a kind that has no gated candidate in this "
                    "project; no target was chosen from the other kind"
                ),
            )
        )
    if not resolved.subjects and not resolved.ambiguous:
        complete = _search_complete(run)
        unresolved.append(
            env.unresolved_row(
                kind="no_results" if complete else "no_results_incomplete",
                project_root=None,
                message=(
                    "no route or event passed the relevance gate"
                    if complete
                    else "no route or event passed the relevance gate, and the search "
                    "was not complete; absence is unproven"
                ),
            )
        )

    allowed = list(kinds) if kinds is not None else list(resolution.RULE_KINDS)
    planned = [
        _entry_plan(model, scope, from_route, caps.max_entries) for model in run.models
    ]
    projects = [
        env.project_block(
            framework=model.graph.framework,
            root=model.root,
            entries_considered=plan.considered,
            total_entries=plan.total,
            entry_routes=plan.routes,
            truncated=plan.truncated,
        )
        for model, plan in zip(run.models, planned)
    ]
    return env.envelope(
        query=query,
        intent="funnel",
        intent_confidence=0.5,
        backend=run.backend,
        model=run.encoder_info.payload() if run.encoder_info else None,
        semantic_search=(
            "used",
            "model2vec+lexical"
            if run.encoder is not None
            else env.lexical_reason(run.vector_note),
        ),
        filters=env.filters_payload(
            scope=scope,
            from_route=from_route,
            top_k=caps.top_k,
            max_depth=caps.max_depth,
            max_paths_per_entry=caps.max_paths_per_entry,
            max_paths_total=caps.max_paths_total,
            max_entries=caps.max_entries,
            event_calls=event_calls,
            kinds=allowed,
            per_kind=False,
            min_relevance=effective_min_relevance(
                allowed,
                override=None,
                vector_available=run.encoder is not None,
            ),
        ),
        projects=projects,
        answer_payload=None,
        results=[],
        unresolved=unresolved,
        gaps=[
            {"project_root": model.root, **row}
            for model in run.models
            for row in _gaps_for(model.graph)
        ],
        journey_graph_status="skipped",
        journey_graph_reason="no resolved target, so no paths were computed",
        event_graph_status="used" if scan is not None else "skipped",
        event_graph_reason=None if scan is not None else "no event scan in this query",
    )


def _hit_result(
    hit: Hit,
    *,
    run: RetrievalRun,
    model: _ProjectModel,
    plan: Any,
    caps: Caps,
    unresolved: list[dict[str, Any]],
) -> dict[str, Any] | None:
    document = hit.document
    match = hit.match_payload()
    framework = model.graph.framework
    evidence = [
        env.evidence_row(
            source_file=document.source_file,
            source_line=document.source_line,
            method=document.method,
            confidence=document.confidence,
            analyzer=document.analyzer,
        )
    ]

    if document.kind == "route":
        route = model.routes_by_path.get(document.title)
        if route is None:
            return None
        funnel = _funnel_for_route(model=model, route=route, plan=plan, caps=caps)
        for row in _unresolved_for(funnel=funnel, plan=plan, caps=caps):
            unresolved.append(row)
        return env.route_result(
            route=funnel.route,
            project_root=model.root,
            framework=framework,
            funnels=funnel.funnels,
            truncated=funnel.truncated,
            depth_limited=funnel.depth_limited,
            paths_available=funnel.paths_available,
            evidence=[*evidence, *funnel.evidence],
            page_file=document.payload.get("page_file"),
            score=hit.score,
            relevance=hit.relevance,
            match=match,
        )

    if document.kind == "event":
        return _event_hit_result(
            document=document,
            hit=hit,
            run=run,
            model=model,
            plan=plan,
            caps=caps,
            unresolved=unresolved,
        )

    if document.kind == "file":
        return env.file_result(
            project_root=model.root,
            framework=framework,
            path=document.payload["path"],
            symbols=document.payload.get("symbols") or [],
            imports=document.payload.get("imports") or [],
            evidence=evidence,
            score=hit.score,
            relevance=hit.relevance,
            match=match,
        )

    if document.kind == "framework":
        return env.framework_result(
            project_root=model.root,
            framework=framework,
            payload=document.payload,
            evidence=[
                env.evidence_row(
                    source_file="package.json",
                    source_line=1,
                    method="framework_detection",
                    confidence=document.confidence,
                    analyzer=env.ANALYZER_DOCUMENT_BUILDER,
                )
            ],
            score=hit.score,
            relevance=hit.relevance,
            match=match,
        )

    if document.kind == "gap":
        return env.gap_result(
            project_root=model.root,
            framework=framework,
            message=document.payload["message"],
            source_file=document.payload.get("source_file"),
            source_line=document.payload.get("source_line"),
            confidence=document.payload.get("confidence", "low"),
            evidence=evidence if document.payload.get("source_file") else [],
            score=hit.score,
            relevance=hit.relevance,
            match=match,
        )

    return None


def _event_hit_result(
    *,
    document: docs_mod.Document,
    hit: Hit,
    run: RetrievalRun,
    model: _ProjectModel,
    plan: Any,
    caps: Caps,
    unresolved: list[dict[str, Any]],
) -> dict[str, Any] | None:
    scan = run.corpus.event_scan
    index = None
    if scan is not None:
        for candidate in scan.indexes:
            if candidate.project_root.resolve() == model.graph.project_root.resolve():
                index = candidate
                break
    if index is None:
        return None
    name = document.payload["name"]
    records = index.by_name(name)
    if not records:
        return None
    links = link_events(index, model.graph).get((index.project_root, name), ())
    if not links:
        unresolved.append(
            env.unresolved_row(
                kind="event_unlinked",
                project_root=model.root,
                message=(
                    f"event {name} resolves but no route is linked to its file; "
                    "journey paths were not computed"
                ),
                source_file=records[0].source_file,
                source_line=records[0].source_line,
            )
        )

    funnels: dict[str, Any] = {}
    evidence: list[dict[str, Any]] = [
        env.evidence_row(
            source_file=record.source_file,
            source_line=record.source_line,
            method=f"event_capture:{record.detector}",
            confidence=record.confidence.value,
            analyzer=env.ANALYZER_EVENT_GRAPH,
        )
        for record in records
    ]
    path_count = 0
    paths_available = 0
    truncated = False
    depth_limited = False
    confidences: list[str] = []
    for link in links:
        route_node = model.routes_by_path.get(link.route)
        if route_node is None:
            continue
        funnel = _funnel_for_route(model=model, route=route_node, plan=plan, caps=caps)
        funnels[link.route] = funnel.funnels.get(link.route, [])
        evidence.extend(funnel.evidence)
        path_count += funnel.path_count
        paths_available += funnel.paths_available
        truncated = truncated or funnel.truncated
        depth_limited = depth_limited or funnel.depth_limited
        confidences.append(funnel.confidence)
        for row in _unresolved_for(funnel=funnel, plan=plan, caps=caps):
            row["message"] = f"{row['message']} (route {link.route})"
            unresolved.append(row)

    return env.event_result(
        name=name,
        project_root=model.root,
        framework=model.graph.framework,
        call_sites=[
            {
                "source_file": record.source_file,
                "source_line": record.source_line,
                "callee": record.callee,
                "detector": record.detector,
            }
            for record in records
        ],
        links=[
            {
                "route": link.route,
                "method": link.method,
                "confidence": link.confidence.value,
            }
            for link in links
        ],
        funnels=funnels,
        truncated=truncated,
        depth_limited=depth_limited,
        paths_available=paths_available,
        evidence=evidence,
        score=hit.score,
        relevance=hit.relevance,
        match=hit.match_payload(),
    )


def _search_complete(run: RetrievalRun) -> bool:
    scan = run.corpus.event_scan
    return (
        run.encoder is not None
        and not run.document_set.truncated
        and (scan is None or scan.complete)
    )


def _validate(
    *,
    top_k: int,
    kinds: Sequence[str] | None,
    min_relevance: float | None,
    scope: str,
    from_route: str | None,
) -> None:
    if top_k < 1 or top_k > 50:
        raise ValueError(f"top_k must be between 1 and 50 (got {top_k})")
    if scope not in {"default", "from", "all_entries"}:
        raise ValueError(f"unknown scope: {scope}")
    if scope == "from" and not from_route:
        raise ValueError("--scope from requires --from ROUTE")
    if min_relevance is not None and not 0.0 <= min_relevance <= 1.0:
        raise ValueError("min_relevance must be between 0 and 1")
    if kinds is not None:
        unknown = sorted(set(kinds) - set(docs_mod.DOCUMENT_KINDS))
        if unknown:
            raise ValueError(
                "unknown result kind(s): "
                + ", ".join(unknown)
                + " (expected "
                + ", ".join(docs_mod.DOCUMENT_KINDS)
                + ")"
            )


def _manifests(
    corpus: corpus_mod.Corpus,
) -> dict[str, tuple[Path, list[Path], dict[str, Any]]]:
    out: dict[str, tuple[Path, list[Path], dict[str, Any]]] = {}
    for graph in corpus.graphs:
        root = env.project_root_for(graph.project_root, corpus.scan_root)
        project_dir = graph.project_root
        files = _project_files(corpus, project_dir)
        out[root] = (project_dir, files, cache_mod.stat_manifest(files, project_dir))
    return out


def _documents_key(root: str, event_calls: Sequence[str]) -> str:
    return cache_mod.cache_key(
        model=None, event_calls=event_calls, settings=f"documents-v1:{root}"
    )


def _load_or_build_documents(
    corpus: corpus_mod.Corpus,
    *,
    encoder: Encoder | None,
    event_calls: Sequence[str],
    manifests: dict[str, tuple[Path, list[Path], dict[str, Any]]],
    cache_enabled: bool,
    rebuild: bool,
    sink: dict[str, Any],
) -> docs_mod.DocumentSet:
    if not cache_enabled or rebuild:
        document_set = docs_mod.build_documents(
            corpus, kinds=None, caps=Caps(), event_scan=corpus.event_scan
        )
        sink["cache"] = "disabled" if not cache_enabled else "rebuilt"
        if cache_enabled:
            _save_documents(corpus, document_set, manifests, event_calls)
        return document_set

    merged: list[docs_mod.Document] = []
    stats: dict[str, dict[str, Any]] = {}
    hits = 0
    misses = 0
    for graph in corpus.graphs:
        root = env.project_root_for(graph.project_root, corpus.scan_root)
        project_dir, files, stat = manifests[root]
        project_key = cache_mod.project_hash(corpus.scan_root, root)
        key = _documents_key(root, event_calls)
        payload = None
        if cache_mod.stat_cache_enabled():
            payload = cache_mod.load(
                project_key=project_key,
                key=key,
                stat_hash=stat["hash"],
                project_root=root,
            )
        content = None
        if payload is None:
            content = cache_mod.file_manifest(files, project_dir)
            payload = cache_mod.load(
                project_key=project_key,
                key=key,
                manifest_hash=content["hash"],
                project_root=root,
            )
        if payload is None:
            misses += 1
            project_set = docs_mod.build_documents(
                corpus,
                kinds=None,
                caps=Caps(),
                event_scan=corpus.event_scan,
                project_roots={root},
            )
            content = content or cache_mod.file_manifest(files, project_dir)
            payload = _document_payload(root, project_set, content, stat["hash"])
            cache_mod.save(project_key=project_key, key=key, payload=payload)
        else:
            hits += 1
        documents = payload["documents"]
        merged.extend(documents)
        stats[root] = {
            "document_count": len(documents),
            "documents_truncated": bool(payload.get("truncated")),
        }
    sink["cache"] = f"{hits} hit / {misses} miss"
    merged.sort(key=lambda document: document.doc_id)
    return docs_mod.DocumentSet(
        documents=tuple(merged),
        truncated=any(item["documents_truncated"] for item in stats.values()),
        stats=stats,
    )


def _document_payload(
    root: str,
    document_set: Any,
    manifest: dict[str, Any],
    stat_hash: str,
) -> dict[str, Any]:
    return {
        "schema": cache_mod.CACHE_SCHEMA,
        "builder_version": cache_mod.BUILDER_VERSION,
        "rhumb_version": __version__,
        "model": None,
        "event_calls": [],
        "settings": f"documents-v1:{root}",
        "project_root": root,
        "stat_hash": stat_hash,
        "manifest": manifest,
        "truncated": document_set.truncated,
        "documents": list(document_set.documents),
    }


def _save_documents(
    corpus: corpus_mod.Corpus,
    document_set: docs_mod.DocumentSet,
    manifests: dict[str, tuple[Path, list[Path], dict[str, Any]]],
    event_calls: Sequence[str],
) -> None:
    for graph in corpus.graphs:
        root = env.project_root_for(graph.project_root, corpus.scan_root)
        documents = tuple(
            document
            for document in document_set.documents
            if document.project_root == root
        )
        project_dir, files, stat = manifests[root]
        content = cache_mod.file_manifest(files, project_dir)
        cache_mod.save(
            project_key=cache_mod.project_hash(corpus.scan_root, root),
            key=_documents_key(root, event_calls),
            payload=_document_payload(
                root, DocumentSetShim(documents, document_set), content, stat["hash"]
            ),
        )


class DocumentSetShim:
    """Tiny adapter so a per-project view keeps the same payload shape."""

    def __init__(self, documents: Sequence[docs_mod.Document], parent: docs_mod.DocumentSet) -> None:
        self.documents = documents
        self.truncated = parent.truncated


def _document_vectors(
    document_set: docs_mod.DocumentSet,
    *,
    corpus: corpus_mod.Corpus,
    manifests: dict[str, tuple[Path, list[Path], dict[str, Any]]],
    event_calls: Sequence[str],
    encoder: Encoder | None,
    info: EncoderInfo | None,
    cache_enabled: bool,
    rebuild: bool,
    sink: dict[str, Any],
) -> list[list[float]] | None:
    if encoder is None:
        sink["vectors"] = "unavailable"
        return None
    if cache_enabled and not rebuild:
        cached = _load_vectors(corpus, document_set, manifests, info, event_calls)
        if cached is not None:
            sink["vectors"] = "cache"
            return cached
    vectors = encoder.encode([document.text for document in document_set.documents])
    sink["vectors"] = "computed"
    if cache_enabled and info is not None:
        _save_vectors(corpus, document_set, manifests, info, vectors, event_calls)
    return vectors


def _vectors_key(root: str, event_calls: Sequence[str]) -> str:
    suffix = ",".join(sorted(event_calls))
    return f"vectors-v1:{root}:{suffix}" if suffix else f"vectors-v1:{root}"


def _load_vectors(
    corpus: corpus_mod.Corpus,
    document_set: docs_mod.DocumentSet,
    manifests: dict[str, tuple[Path, list[Path], dict[str, Any]]],
    info: EncoderInfo | None,
    event_calls: Sequence[str],
) -> list[list[float]] | None:
    if info is None:
        return None
    ids = [document.doc_id for document in document_set.documents]
    merged: list[list[float]] = []
    for graph in corpus.graphs:
        root = env.project_root_for(graph.project_root, corpus.scan_root)
        documents = [
            document for document in document_set.documents if document.project_root == root
        ]
        if not documents:
            continue
        project_dir, files, stat = manifests[root]
        project_key = cache_mod.project_hash(corpus.scan_root, root)
        key = cache_mod.cache_key(
            model=info.payload(),
            event_calls=event_calls,
            settings=_vectors_key(root, event_calls),
        )
        payload = None
        if cache_mod.stat_cache_enabled():
            payload = cache_mod.load(
                project_key=project_key,
                key=key,
                stat_hash=stat["hash"],
                project_root=root,
            )
        if payload is None:
            content = cache_mod.file_manifest(files, project_dir)
            payload = cache_mod.load(
                project_key=project_key,
                key=key,
                manifest_hash=content["hash"],
                project_root=root,
            )
        if payload is None:
            return None
        rows = payload.get("vectors") or {}
        ordered = [rows.get(document.doc_id) for document in documents]
        if any(row is None for row in ordered):
            return None
        merged.extend(ordered)
    return merged if len(merged) == len(ids) else None


def _save_vectors(
    corpus: corpus_mod.Corpus,
    document_set: docs_mod.DocumentSet,
    manifests: dict[str, tuple[Path, list[Path], dict[str, Any]]],
    info: EncoderInfo,
    vectors: Sequence[Sequence[float]],
    event_calls: Sequence[str],
) -> None:
    by_id = {
        document.doc_id: list(map(float, vector))
        for document, vector in zip(document_set.documents, vectors)
    }
    for graph in corpus.graphs:
        root = env.project_root_for(graph.project_root, corpus.scan_root)
        documents = [
            document for document in document_set.documents if document.project_root == root
        ]
        if not documents:
            continue
        project_dir, files, stat = manifests[root]
        content = cache_mod.file_manifest(files, project_dir)
        cache_mod.save(
            project_key=cache_mod.project_hash(corpus.scan_root, root),
            key=cache_mod.cache_key(
                model=info.payload(),
                event_calls=event_calls,
                settings=_vectors_key(root, event_calls),
            ),
            payload={
                "schema": cache_mod.CACHE_SCHEMA,
                "builder_version": cache_mod.BUILDER_VERSION,
                "rhumb_version": __version__,
                "model": info.payload(),
                "event_calls": [],
                "settings": _vectors_key(root, event_calls),
                "project_root": root,
                "stat_hash": stat["hash"],
                "manifest": content,
                "vectors": {
                    document.doc_id: by_id[document.doc_id] for document in documents
                },
            },
        )


def _project_files(corpus: corpus_mod.Corpus, project_dir: Path) -> list[Path]:
    files: list[Path] = []
    project_resolved = project_dir.resolve()
    for raw in corpus.context.corpus.get("files", {}).get("code", ()):
        path = Path(raw)
        candidate = path if path.is_absolute() else path.resolve()
        if candidate.is_relative_to(project_resolved):
            files.append(path)
    return files
