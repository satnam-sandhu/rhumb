"""Turn gated retrieval hits into one funnel target per project.

Pure: hits and a kind hint go in, a resolution comes out. No path enumeration,
no envelope shaping, no gate changes.

Rules (matching Wave 2's per-project behaviour):

* explicit ``--kind`` wins over a noun hint;
* a noun in the query ("my activation **event** is ...") narrows the kind;
* one candidate in a project becomes a subject;
* more than one is ``ambiguous_target`` with the complete candidate set;
* a hint that cannot be met is disclosed, never bypassed with the other kind.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from rhumb.query.index import Hit
from rhumb.query.text import normalize_tokens

KIND_NOUNS: tuple[tuple[str, str], ...] = (
    ("event", "event"),
    ("events", "event"),
    ("analytics", "event"),
    ("tracked", "event"),
    ("route", "route"),
    ("routes", "route"),
    ("page", "route"),
    ("pages", "route"),
    ("screen", "route"),
    ("screens", "route"),
    ("url", "route"),
    ("path", "route"),
    ("paths", "route"),
)

RULE_KINDS = ("route", "event")


@dataclass(frozen=True)
class RetrievalSubject:
    project_root: str
    kind: str
    title: str
    doc_id: str
    score: float
    relevance: float
    rrf: float
    lexical_rank: int | None
    vector_rank: int | None

    def target_resolution(self, backend: str) -> dict[str, object]:
        return {
            "method": "retrieval",
            "backend": backend,
            "kind": self.kind,
            "score": self.score,
            "relevance": self.relevance,
            "candidates": [],
        }


@dataclass(frozen=True)
class RetrievalResolution:
    subjects: tuple[RetrievalSubject, ...]
    ambiguous: tuple[tuple[str, tuple[str, ...]], ...]
    unmet_hint: tuple[str, ...]


def kind_hint(query: str | None) -> str | None:
    """Earliest kind noun in the query, if any."""
    if not query:
        return None
    tokens = normalize_tokens(query)
    best: tuple[int, str] | None = None
    for index, token in enumerate(tokens):
        for word, kind in KIND_NOUNS:
            if token == word and (best is None or index < best[0]):
                best = (index, kind)
    return best[1] if best else None


def resolve_retrieval(
    hits: Sequence[Hit],
    *,
    kinds: Sequence[str] | None = None,
    hint: str | None = None,
) -> RetrievalResolution:
    allowed = set(kinds) if kinds is not None else set(RULE_KINDS)
    chosen_hint = hint if hint in allowed else None

    by_project: dict[str, list[Hit]] = {}
    for hit in hits:
        if hit.document.kind not in allowed:
            continue
        by_project.setdefault(hit.document.project_root, []).append(hit)

    subjects: list[RetrievalSubject] = []
    ambiguous: list[tuple[str, tuple[str, ...]]] = []
    unmet: list[str] = []

    for project in sorted(by_project):
        candidates = by_project[project]
        if chosen_hint is not None:
            hinted = [hit for hit in candidates if hit.document.kind == chosen_hint]
            if not hinted:
                unmet.append(project)
                continue
            candidates = hinted
        if len(candidates) == 1:
            hit = candidates[0]
            subjects.append(
                RetrievalSubject(
                    project_root=project,
                    kind=hit.document.kind,
                    title=hit.document.title,
                    doc_id=hit.document.doc_id,
                    score=hit.score,
                    relevance=hit.relevance,
                    rrf=hit.rrf,
                    lexical_rank=hit.lexical_rank,
                    vector_rank=hit.vector_rank,
                )
            )
        else:
            ambiguous.append(
                (
                    project,
                    tuple(
                        hit.document.doc_id
                        for hit in sorted(
                            candidates,
                            key=lambda item: (
                                -item.rrf,
                                item.document.kind,
                                item.document.title,
                                item.document.doc_id,
                            ),
                        )
                    ),
                )
            )

    return RetrievalResolution(
        subjects=tuple(subjects),
        ambiguous=tuple(ambiguous),
        unmet_hint=tuple(unmet),
    )
