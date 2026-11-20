"""Lower layer shared by the funnel and locate pipelines.

`corpus` owns scan + extraction + optional event scan. It deliberately knows
nothing about `query.funnels`: funnels builds its own `_ProjectModel` and entry
plans from this object, so there is exactly one path assembler.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from rhumb.analysis import AnalysisContext, run_prerequisites
from rhumb.events import EventScan, extract_events
from rhumb.journey import extract_journeys
from rhumb.journeys.types import JourneyGraph


@dataclass(frozen=True)
class Corpus:
    context: AnalysisContext
    scan_root: Path
    graphs: tuple[JourneyGraph, ...]
    event_scan: EventScan | None = None


def build(
    path: str | Path,
    *,
    need_events: bool,
    event_calls: Sequence[str] = (),
) -> Corpus:
    """Scan, extract routes, and optionally scan analytics events — once."""
    context = run_prerequisites(Path(path))
    graphs = tuple(extract_journeys(context, build_paths=False))
    scan = extract_events(context, event_calls=event_calls) if need_events else None
    return Corpus(
        context=context,
        scan_root=context.project_path,
        graphs=graphs,
        event_scan=scan,
    )
