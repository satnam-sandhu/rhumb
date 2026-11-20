"""Coverage disclosure rows, shared by event and retrieval answers.

Only a complete search may be phrased as absence. This module turns scan and
index limitations into explicit ``unresolved`` rows so no caller has to remember
the vocabulary.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping

from rhumb.events import EventScan
from rhumb.query import envelope as env


def coverage_rows(
    scan: EventScan,
    unresolved: list[dict[str, Any]],
    root_by_path: Mapping[Path, str],
) -> None:
    """Disclose event-scan gaps once per project."""
    for index in scan.indexes:
        reasons = index.coverage.reasons()
        if not reasons:
            continue
        detail = ", ".join(f"{count} {reason}" for reason, count in reasons.items())
        unresolved.append(
            env.unresolved_row(
                kind="event_scan_incomplete",
                project_root=root_by_path.get(index.project_root),
                message=(
                    f"event scan coverage is incomplete ({detail}); "
                    "an absent event name is not proof of absence"
                ),
            )
        )
    if scan.unassigned_files:
        unresolved.append(
            env.unresolved_row(
                kind="unassigned",
                project_root=None,
                message=(
                    f"{len(scan.unassigned_files)} source file(s) are outside every "
                    "detected project and were not scanned for events"
                ),
            )
        )


def document_truncation_rows(
    stats: Mapping[str, Mapping[str, Any]],
    unresolved: list[dict[str, Any]],
) -> None:
    for root in sorted(stats):
        item = stats[root]
        if item.get("documents_truncated"):
            unresolved.append(
                env.unresolved_row(
                    kind="index_truncated",
                    project_root=root,
                    message=(
                        "the document index hit its per-project cap; "
                        "results may omit lower-ranked documents"
                    ),
                )
            )
