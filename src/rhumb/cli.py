from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from rhumb.analysis import print_prerequisites, run_prerequisites
from rhumb.instrument import run_instrument
from rhumb.journey import run_journey
from rhumb.query import query_codebase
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
        help="Path to the project folder to analyze",
    )
    parser.add_argument(
        "--journey",
        action="store_true",
        help="Emit JSON map: end route → inbound journey paths",
    )
    parser.add_argument(
        "--instrument",
        action="store_true",
        help="Detect PostHog initialization and instrumentation",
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
    query.add_argument("--top-k", type=int, default=5, help="Max paths shown per project")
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
        )
    ) or bool(args.event_calls)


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

    if query_mode and (args.journey or args.instrument):
        parser.error(
            "--query/--intent/--target/--event/--event-call cannot be combined with "
            "--journey or --instrument"
        )
    if not query_mode and not args.journey and not args.instrument:
        parser.error("Specify at least one mode: --journey, --instrument, or --query")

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
    if args.target is not None and args.event is not None:
        raise ValueError("pass --target ROUTE or --event NAME, not both")
    if (
        args.query is None
        and args.target is None
        and args.event is None
        and intent == "funnel"
    ):
        if args.event_calls:
            raise ValueError(
                "--event-call needs a question to answer: pass --query TEXT or --event NAME"
            )
        raise ValueError("query mode needs --query TEXT or --target ROUTE or --event NAME")

    started = time.perf_counter()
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
    )
    elapsed_ms = (time.perf_counter() - started) * 1000

    if args.format == "text":
        print(render(payload))
    else:
        print(json.dumps(payload, indent=2, ensure_ascii=False))

    if args.verbose:
        _print_query_verbose(payload, elapsed_ms)

    answer = payload.get("answer")
    if args.fail_on_empty and (answer is None or answer["path_count"] == 0):
        return EXIT_EMPTY
    return EXIT_OK


def _print_query_verbose(payload: dict, elapsed_ms: float) -> None:
    print("Mode: query (verbose)", file=sys.stderr)
    print(f"Backend: {payload['backend']}", file=sys.stderr)
    print(f"Elapsed: {elapsed_ms:.1f} ms", file=sys.stderr)
    for block in payload["projects"]:
        print(
            "  [{root}] framework={framework} entries={considered}/{total} "
            "truncated={truncated}".format(
                root=block["root"],
                framework=block["framework"],
                considered=block["entries_considered"],
                total=block["total_entries"],
                truncated="yes" if block["truncated"] else "no",
            ),
            file=sys.stderr,
        )
    for result in payload["results"]:
        data = result["data"]
        if result["kind"] == "event":
            print(
                "  event {name}: sites={sites} links={links} "
                "paths={count}/{available} truncated={truncated} depth_limited={depth}".format(
                    name=data["name"],
                    sites=len(data["call_sites"]),
                    links=",".join(data["linked_routes"]) or "-",
                    count=sum(len(paths) for paths in data["funnels"].values()),
                    available=data["paths_available"],
                    truncated="yes" if data["truncated"] else "no",
                    depth="yes" if data["depth_limited"] else "no",
                ),
                file=sys.stderr,
            )
            continue
        print(
            "  {route}: paths={count}/{available} truncated={truncated} "
            "depth_limited={depth}".format(
                route=data["route"],
                count=len(data["funnels"].get(data["route"], [])),
                available=data["paths_available"],
                truncated="yes" if data["truncated"] else "no",
                depth="yes" if data["depth_limited"] else "no",
            ),
            file=sys.stderr,
        )
    print(f"Unresolved: {len(payload['unresolved'])}", file=sys.stderr)


if __name__ == "__main__":
    raise SystemExit(main())
