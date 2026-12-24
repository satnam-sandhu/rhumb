from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from rhumb.analysis import print_prerequisites, run_prerequisites
from rhumb.endpoints import extract_endpoints
from rhumb.instrument import run_instrument
from rhumb.journey import run_journey
from rhumb.query import query_codebase, warm_retrieval
from rhumb.query.model import ModelUnavailable
from rhumb.query.render import render

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_EMPTY = 3


def validate_project_path(path: Path) -> Path:
    resolved = path.resolve()

    if not resolved.exists():
        raise ValueError(f"Path does not exist: {resolved}")
    if not resolved.is_dir():
        raise ValueError(f"Path is not a directory: {resolved}")

    return resolved


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Rhumb — constant-bearing journeys through your app."
        ),
    )
    parser.add_argument(
        "path",
        type=Path,
        nargs="?",
        help="Path to the project folder to analyze (optional for --warmup)",
    )
    parser.add_argument(
        "--warmup",
        action="store_true",
        help=(
            "Download/cache the pinned embedding model (and, with a path, that "
            "project's document vectors) without answering a query"
        ),
    )
    parser.add_argument(
        "--journey",
        action="store_true",
        help="Emit JSON map: end route → inbound journey paths",
    )
    parser.add_argument(
        "--endpoints",
        action="store_true",
        help=(
            "Emit JSON HTTP endpoints for supported Python backends "
            "(FastAPI, Flask, Django)"
        ),
    )
    parser.add_argument(
        "--instrument",
        action="store_true",
        help="Detect PostHog initialization and instrumentation",
    )
    parser.add_argument(
        "--agent-bundle",
        metavar="DIR",
        default=None,
        help=(
            "Write a rhumb.agent.v1 bundle (mappings, chunks, local pinned "
            "embeddings) to DIR atomically; print manifest.json on success"
        ),
    )
    parser.add_argument(
        "--max-files",
        type=int,
        default=None,
        help="Agent bundle file cap (default 3000)",
    )
    parser.add_argument(
        "--max-chunks",
        type=int,
        default=None,
        help="Agent bundle chunk cap (default 4000)",
    )
    parser.add_argument(
        "--verbose",
        "-v",
        action="store_true",
        help="Print detection + route/edge detail on stderr",
    )

    query = parser.add_argument_group("query mode")
    query.add_argument(
        "--query",
        metavar="TEXT",
        default=None,
        help='Natural-language question, e.g. "what leads to /checkout?"',
    )
    query.add_argument(
        "--intent",
        choices=["funnel", "locate", "architecture", "impact", "runtime"],
        default=None,
        help=(
            "Intent override. Only 'funnel' is implemented in this build; "
            "the others return an explicit unavailable capability report."
        ),
    )
    query.add_argument(
        "--target",
        metavar="ROUTE",
        default=None,
        help="Target route path (skips target extraction from --query text)",
    )
    query.add_argument(
        "--event",
        metavar="NAME",
        default=None,
        help="Target analytics event name (Wave 2)",
    )
    query.add_argument(
        "--event-call",
        dest="event_calls",
        metavar="CALLEE",
        action="append",
        default=[],
        help=(
            "Custom analytics callee to treat as an event capture, e.g. trackEvent "
            "or analytics.track (repeatable)"
        ),
    )
    query.add_argument(
        "--scope",
        choices=["default", "from", "all_entries"],
        default=None,
        help=(
            "default = single default start route; from = paths from --from; "
            "all_entries = enumerate from every entry route (query default)"
        ),
    )
    query.add_argument(
        "--from",
        dest="from_route",
        metavar="ROUTE",
        default=None,
        help="Start route for --scope from",
    )
    query.add_argument(
        "--kind",
        dest="kinds",
        metavar="KIND",
        action="append",
        choices=["file", "framework", "route", "event", "gap"],
        default=None,
        help=(
            "Restrict locate result kinds (repeatable). For a funnel, restricts "
            "retrieval to that target kind."
        ),
    )
    query.add_argument(
        "--per-kind",
        action="store_true",
        help="Return top-k results independently per kind (locate)",
    )
    query.add_argument(
        "--min-relevance",
        type=float,
        default=None,
        help="Override every calibrated per-kind relevance threshold",
    )
    query.add_argument(
        "--model",
        default=None,
        help="Encoder override (default: the pinned model2vec model)",
    )
    query.add_argument(
        "--offline",
        action="store_true",
        help="Use cached model weights only; never download",
    )
    query.add_argument(
        "--require-vectors",
        action="store_true",
        help="Fail instead of falling back to lexical-only retrieval",
    )
    query.add_argument(
        "--no-vectors",
        action="store_true",
        help="Skip the embedding model and answer from lexical retrieval only",
    )
    query.add_argument(
        "--no-cache",
        action="store_true",
        help="Disable the query document/vector cache",
    )
    query.add_argument(
        "--rebuild-index",
        action="store_true",
        help="Ignore the existing query cache and rebuild",
    )
    query.add_argument("--top-k", type=int, default=5, help="Max paths/results shown per project")
    query.add_argument("--max-depth", type=int, default=5, help="Max edges per path")
    query.add_argument(
        "--max-paths",
        dest="max_paths_per_entry",
        type=int,
        default=40,
        help="Max paths enumerated per entry route",
    )
    query.add_argument(
        "--max-paths-total",
        type=int,
        default=200,
        help="Max paths kept per project before --top-k",
    )
    query.add_argument(
        "--max-entries",
        type=int,
        default=50,
        help="Max entry routes enumerated per project",
    )
    query.add_argument(
        "--format",
        choices=["json", "text"],
        default="json",
        help="Output format (default: json)",
    )
    query.add_argument(
        "--fail-on-empty",
        action="store_true",
        help="Exit 3 when no funnel paths were found",
    )
    return parser


def _is_query_mode(args: argparse.Namespace) -> bool:
    return any(
        value is not None
        for value in (
            args.query,
            args.intent,
            args.target,
            args.event,
            args.scope,
            args.from_route,
            args.kinds,
            args.min_relevance,
            args.model,
        )
    ) or bool(
        args.event_calls
        or args.per_kind
        or args.offline
        or args.require_vectors
        or args.no_vectors
        or args.no_cache
        or args.rebuild_index
    )


def _warmup_conflict(args: argparse.Namespace) -> bool:
    """True when flags asking a question were passed alongside ``--warmup``.

    ``--offline`` and ``--model`` are allowed: they describe *how* to provision.
    """
    return any(
        value is not None
        for value in (
            args.query,
            args.intent,
            args.target,
            args.event,
            args.scope,
            args.from_route,
            args.kinds,
            args.min_relevance,
        )
    ) or bool(
        args.event_calls
        or args.per_kind
        or args.no_cache
        or args.rebuild_index
        or args.no_vectors
        or args.require_vectors
        or args.journey
        or args.instrument
        or args.endpoints
        or args.agent_bundle is not None
    )


def _ensure_utf8_streams() -> None:
    """Make piped output encoding-safe on Windows consoles.

    ``rhumb ... --format text`` prints real route text and arrows. When stdout is
    a pipe on Windows it can default to cp1252, which raised UnicodeEncodeError
    (a ValueError, so it was reported as a generic CLI error).
    """
    for stream in (sys.stdout, sys.stderr):
        encoding = (getattr(stream, "encoding", "") or "").lower().replace("-", "")
        if encoding == "utf8":
            continue
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError, OSError):
            continue


def main(argv: list[str] | None = None) -> int:
    _ensure_utf8_streams()
    parser = _build_parser()
    args = parser.parse_args(argv)

    query_mode = _is_query_mode(args)

    if args.warmup:
        if args.no_vectors:
            parser.error("--warmup cannot be combined with --no-vectors")
        if args.require_vectors:
            parser.error("--warmup always provisions vectors; drop --require-vectors")
        if _warmup_conflict(args):
            parser.error(
                "--warmup cannot be combined with --journey, --instrument, "
                "--endpoints, --agent-bundle, or query mode"
            )
        try:
            return _run_warmup(args)
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return EXIT_ERROR

    if args.agent_bundle is not None:
        if query_mode or args.journey or args.instrument or args.endpoints:
            parser.error(
                "--agent-bundle cannot be combined with --journey, --endpoints, "
                "--instrument, or query mode"
            )
        if args.path is None:
            parser.error("a project path is required for --agent-bundle")
        try:
            project_path = validate_project_path(args.path)
            return _run_agent_bundle(args, project_path)
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return EXIT_ERROR

    if args.max_files is not None or args.max_chunks is not None:
        parser.error("--max-files and --max-chunks are only valid with --agent-bundle")

    if args.endpoints:
        if query_mode or args.journey or args.instrument:
            parser.error(
                "--endpoints cannot be combined with --journey, --instrument, "
                "or query mode"
            )
        if args.path is None:
            parser.error("a project path is required for --endpoints")
        try:
            return _run_endpoints(args)
        except ValueError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return EXIT_ERROR

    if query_mode and (args.journey or args.instrument):
        parser.error(
            "--query/--intent/--target/--event/--event-call cannot be combined with "
            "--journey or --instrument"
        )
    if not query_mode and not args.journey and not args.instrument:
        parser.error(
            "Specify at least one mode: --journey, --endpoints, --instrument, "
            "--agent-bundle, or --query"
        )
    if args.path is None:
        parser.error("a project path is required for --journey, --instrument, or --query")

    try:
        project_path = validate_project_path(args.path)

        if query_mode:
            return _run_query(args, project_path)

        context = run_prerequisites(project_path)
        if args.verbose or args.instrument:
            print_prerequisites(context)
            if args.journey or args.instrument:
                print(file=sys.stderr)

        if args.journey:
            run_journey(context, verbose=args.verbose)
        if args.instrument:
            if args.journey:
                print(file=sys.stderr)
            run_instrument(context)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return EXIT_ERROR
    except KeyboardInterrupt:
        print("Interrupted.", file=sys.stderr)
        return 130

    return EXIT_OK


def _run_query(args: argparse.Namespace, project_path: Path) -> int:
    intent = args.intent or "funnel"
    if args.require_vectors and args.no_vectors:
        raise ValueError("--require-vectors and --no-vectors are mutually exclusive")
    if args.target is not None and args.event is not None:
        raise ValueError("pass --target ROUTE or --event NAME, not both")
    if intent == "locate":
        if not args.query:
            raise ValueError("--intent locate needs --query TEXT")
        if args.target is not None or args.event is not None:
            raise ValueError("locate does not take --target or --event")
    elif intent == "funnel" and (
        args.query is None
        and args.target is None
        and args.event is None
    ):
        if args.event_calls:
            raise ValueError(
                "--event-call needs a question to answer: pass --query TEXT or --event NAME"
            )
        raise ValueError("query mode needs --query TEXT or --target ROUTE or --event NAME")

    started = time.perf_counter()
    diagnostics: dict = {}
    payload = query_codebase(
        project_path,
        args.query,
        scope=args.scope or "all_entries",
        from_route=args.from_route,
        top_k=args.top_k,
        max_depth=args.max_depth,
        max_paths_per_entry=args.max_paths_per_entry,
        max_paths_total=args.max_paths_total,
        max_entries=args.max_entries,
        intent=args.intent,
        route=args.target,
        event=args.event,
        event_calls=tuple(args.event_calls),
        kinds=args.kinds,
        min_relevance=args.min_relevance,
        per_kind=args.per_kind,
        model=args.model,
        offline=args.offline,
        require_vectors=args.require_vectors,
        vectors=not args.no_vectors,
        cache=not args.no_cache,
        rebuild_index=args.rebuild_index,
        diagnostics=diagnostics,
    )
    elapsed_ms = (time.perf_counter() - started) * 1000

    # A lexical fallback is a fact about the environment, not a diagnostic:
    # say it once on stderr even without -v, and never on stdout.
    if diagnostics.get("vector_warning") and not args.verbose:
        print(f"warning: {diagnostics['vector_warning']}", file=sys.stderr)

    if args.format == "text":
        print(render(payload))
    else:
        print(json.dumps(payload, indent=2, ensure_ascii=False))

    if args.verbose:
        _print_query_verbose(payload, elapsed_ms, diagnostics)

    answer = payload.get("answer")
    if args.fail_on_empty:
        if answer is None:
            return EXIT_EMPTY
        if answer.get("kind") == "locate":
            if answer.get("result_count", 0) == 0:
                return EXIT_EMPTY
        elif answer.get("path_count", 0) == 0:
            return EXIT_EMPTY
    return EXIT_OK


def _run_agent_bundle(args: argparse.Namespace, project_path: Path) -> int:
    """Build the bundle atomically; print manifest.json on success."""
    from rhumb.bundle import BundleError, build_agent_bundle
    from rhumb.bundle.core import (
        DEFAULT_MAX_CHUNKS,
        DEFAULT_MAX_FILES,
    )

    try:
        manifest = build_agent_bundle(
            project_path,
            args.agent_bundle,
            max_files=args.max_files if args.max_files is not None else DEFAULT_MAX_FILES,
            max_chunks=args.max_chunks if args.max_chunks is not None else DEFAULT_MAX_CHUNKS,
        )
    except BundleError as exc:
        raise ValueError(str(exc)) from exc

    print(
        json.dumps(
            manifest,
            indent=2,
            sort_keys=True,
            ensure_ascii=False,
            allow_nan=False,
        )
    )
    if args.verbose:
        print("Mode: agent-bundle (verbose)", file=sys.stderr)
        for filename, spec in manifest["outputs"].items():
            print(f"{filename}: {spec['count']} rows", file=sys.stderr)
        print(
            f"embedding: {manifest['embedding']['model']} "
            f"({manifest['embedding']['dimension']}d)",
            file=sys.stderr,
        )
    return EXIT_OK


def _run_endpoints(args: argparse.Namespace) -> int:
    """Emit the Python endpoint envelope; verbose counts go to stderr."""
    project_path = validate_project_path(args.path)
    started = time.perf_counter()
    payload = extract_endpoints(project_path)
    elapsed_ms = (time.perf_counter() - started) * 1000

    print(json.dumps(payload, indent=2, ensure_ascii=False))
    if args.verbose:
        print("Mode: endpoints (verbose)", file=sys.stderr)
        print(f"Elapsed: {elapsed_ms:.1f} ms", file=sys.stderr)
        for project in payload["projects"]:
            print(
                "  [{root}] framework={framework} endpoints={count} gaps={gaps}".format(
                    root=project["root"],
                    framework=project["framework"],
                    count=len(project["endpoints"]),
                    gaps=len(project["gaps"]),
                ),
                file=sys.stderr,
            )
    return EXIT_OK


def _run_warmup(args: argparse.Namespace) -> int:
    """Provision the encoder, and the project cache when a path was given."""
    project_path = validate_project_path(args.path) if args.path is not None else None
    try:
        payload = warm_retrieval(
            project_path,
            model=args.model,
            offline=args.offline,
        )
    except ModelUnavailable as exc:
        raise ValueError(str(exc)) from exc
    print(json.dumps(payload, indent=2, ensure_ascii=False))
    if args.verbose:
        print(
            f"model: {payload['model']['name']}@{payload['model']['revision']}",
            file=sys.stderr,
        )
        if project_path is not None:
            print(f"documents: {payload['documents']}", file=sys.stderr)
    return EXIT_OK


def _print_query_verbose(
    payload: dict, elapsed_ms: float, diagnostics: dict | None = None
) -> None:
    diagnostics = diagnostics or {}
    print("Mode: query (verbose)", file=sys.stderr)
    print(f"Backend: {payload['backend']}", file=sys.stderr)
    if payload.get("model"):
        print(f"Model: {payload['model']['name']}@{payload['model']['revision']}", file=sys.stderr)
    print(f"Elapsed: {elapsed_ms:.1f} ms", file=sys.stderr)
    for key in (
        "cache",
        "index_cache",
        "document_count",
        "documents_truncated",
        "vectors",
        "vector_note",
    ):
        if key in diagnostics:
            print(f"{key}: {diagnostics[key]}", file=sys.stderr)
    if diagnostics.get("vector_warning"):
        print(f"warning: {diagnostics['vector_warning']}", file=sys.stderr)
    for block in payload["projects"]:
        print(
            "  [{root}] framework={framework} entries={considered}/{total} "
            "truncated={truncated} docs={docs}".format(
                root=block["root"],
                framework=block["framework"],
                considered=block["entries_considered"],
                total=block["total_entries"],
                truncated="yes" if block["truncated"] else "no",
                docs=block.get("document_count", "-"),
            ),
            file=sys.stderr,
        )
    for result in payload["results"]:
        data = result["data"]
        print(
            "  {kind} {title}  score={score} relevance={relevance}".format(
                kind=result["kind"],
                title=result["title"],
                score=result["score"],
                relevance=result["relevance"],
            ),
            file=sys.stderr,
        )
        if result["kind"] == "event":
            print(
                "    sites={sites} links={links} paths={count}/{available}".format(
                    sites=len(data.get("call_sites") or []),
                    links=",".join(data.get("linked_routes") or []) or "-",
                    count=sum(len(paths) for paths in (data.get("funnels") or {}).values()),
                    available=data.get("paths_available", 0),
                ),
                file=sys.stderr,
            )
        elif result["kind"] == "route":
            print(
                "    paths={count}/{available} truncated={truncated} depth_limited={depth}".format(
                    count=len((data.get("funnels") or {}).get(data.get("route"), [])),
                    available=data.get("paths_available", 0),
                    truncated="yes" if data.get("truncated") else "no",
                    depth="yes" if data.get("depth_limited") else "no",
                ),
                file=sys.stderr,
            )
    print(f"Unresolved: {len(payload['unresolved'])}", file=sys.stderr)


if __name__ == "__main__":
    raise SystemExit(main())
