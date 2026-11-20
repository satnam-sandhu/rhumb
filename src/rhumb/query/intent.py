"""Wave 1 intent + target resolution: rules only, no model, no guessing.

Everything here is pure: text and a route table go in, a resolution comes out.
Ambiguity is returned as *all* candidates plus an explicit flag, never silently
collapsed to one route.

Wave 2 adds event targets. Resolution is lexical but not fuzzy: exact, then
case-insensitive-exact, then a normalized token match (``paymentCompleted`` ↔
``payment completed``). There is no similarity threshold here — a typo is a miss,
and the caller reports the miss with its coverage caveat.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Sequence

from rhumb.journeys.types import RouteNode
from rhumb.query.envelope import IMPLEMENTED_INTENTS
from rhumb.query.text import normalize_tokens

#: A route-ish token in free text: starts with ``/`` after a word boundary.
#: ``$`` is included because TanStack Router uses ``/project/$projectId``.
ROUTE_TOKEN = re.compile(r"(?<![\w/])/[A-Za-z0-9._~:/%@+$-]*")

#: (keyword, intent) — earliest keyword wins, longest breaks ties.
INTENT_KEYWORDS: tuple[tuple[str, str], ...] = (
    ("what leads to", "funnel"),
    ("leads to", "funnel"),
    ("how do users reach", "funnel"),
    ("what leads", "funnel"),
    ("path to", "funnel"),
    ("paths to", "funnel"),
    ("funnel", "funnel"),
    ("inbound", "funnel"),
    ("where is", "locate"),
    ("where are", "locate"),
    ("what breaks", "impact"),
    ("impact of", "impact"),
    ("who calls", "architecture"),
    ("what calls", "architecture"),
    ("unreachable", "runtime"),
    ("orphan", "runtime"),
)

DEFAULT_INTENT = "funnel"
DEFAULT_INTENT_CONFIDENCE = 0.5
KEYWORD_INTENT_CONFIDENCE = 0.9
EXPLICIT_INTENT_CONFIDENCE = 1.0

#: ``IMPLEMENTED_INTENTS`` lives in ``envelope`` so the dispatch gate and the
#: capability report can never disagree. Re-exported here for Wave 1 importers.

_TRAILING_PUNCTUATION = ".,;:!?)]}'\""


@dataclass(frozen=True)
class IntentResolution:
    intent: str
    confidence: float
    target: str | None


@dataclass(frozen=True)
class ProjectRoutes:
    project_root: str
    routes: tuple[RouteNode, ...]


@dataclass(frozen=True)
class TargetMatch:
    project_root: str
    route: RouteNode
    method: str  # "exact" | "casefold"


@dataclass(frozen=True)
class AmbiguousMatch:
    project_root: str
    candidates: tuple[str, ...]


@dataclass(frozen=True)
class TargetResolution:
    target: str
    matches: tuple[TargetMatch, ...]
    ambiguous: tuple[AmbiguousMatch, ...]


def normalize_target(value: str) -> str:
    """Collapse ``//`` and drop a trailing ``/`` (except for the root)."""
    collapsed = re.sub(r"/{2,}", "/", value.strip())
    if len(collapsed) > 1:
        collapsed = collapsed.rstrip("/")
    return collapsed or "/"


def extract_route_targets(text: str | None) -> list[str]:
    """Route-shaped tokens in the query, longest first, order-stable."""
    if not text:
        return []
    found: list[str] = []
    for match in ROUTE_TOKEN.finditer(text):
        token = match.group(0)
        while token and token[-1] in _TRAILING_PUNCTUATION:
            token = token[:-1]
        if len(token) < 2:
            continue
        normalized = normalize_target(token)
        if normalized not in found:
            found.append(normalized)
    return sorted(found, key=lambda item: (-len(item), item))


def classify(
    query: str | None,
    *,
    explicit_intent: str | None = None,
    explicit_target: str | None = None,
) -> IntentResolution:
    """Pick an intent and a raw target; never matches the target to routes."""
    targets = extract_route_targets(query)
    target = normalize_target(explicit_target) if explicit_target else None
    if target is None and targets:
        target = targets[0]

    if explicit_intent is not None:
        return IntentResolution(
            intent=explicit_intent,
            confidence=EXPLICIT_INTENT_CONFIDENCE,
            target=target,
        )

    text = (query or "").casefold()
    best: tuple[int, str, str] | None = None
    for keyword, intent in INTENT_KEYWORDS:
        index = text.find(keyword)
        if index < 0:
            continue
        candidate = (index, keyword, intent)
        if (
            best is None
            or candidate[0] < best[0]
            or (candidate[0] == best[0] and len(candidate[1]) > len(best[1]))
        ):
            best = candidate

    if best is None:
        return IntentResolution(
            intent=DEFAULT_INTENT,
            confidence=DEFAULT_INTENT_CONFIDENCE,
            target=target,
        )

    return IntentResolution(
        intent=best[2],
        confidence=KEYWORD_INTENT_CONFIDENCE,
        target=target,
    )


def resolve_target(
    target: str,
    projects: Sequence[ProjectRoutes],
) -> TargetResolution:
    """Match one route path against each project, preserving ambiguity.

    Exact matches win per project. Otherwise every case-insensitive match is
    returned; more than one means the caller must surface all candidates.
    """
    normalized = normalize_target(target)
    folded = normalized.casefold()
    matches: list[TargetMatch] = []
    ambiguous: list[AmbiguousMatch] = []

    for project in projects:
        exact = [
            route
            for route in project.routes
            if not route.is_wildcard and route.url_path == normalized
        ]
        if len(exact) == 1:
            matches.append(TargetMatch(project.project_root, exact[0], "exact"))
            continue
        if len(exact) > 1:
            ambiguous.append(
                AmbiguousMatch(
                    project.project_root,
                    tuple(sorted(route.url_path for route in exact)),
                )
            )
            continue

        folded_matches = [
            route
            for route in project.routes
            if not route.is_wildcard and route.url_path.casefold() == folded
        ]
        if len(folded_matches) == 1:
            matches.append(TargetMatch(project.project_root, folded_matches[0], "casefold"))
        elif len(folded_matches) > 1:
            ambiguous.append(
                AmbiguousMatch(
                    project.project_root,
                    tuple(sorted(route.url_path for route in folded_matches)),
                )
            )

    return TargetResolution(
        target=normalized,
        matches=tuple(matches),
        ambiguous=tuple(ambiguous),
    )


# --- event targets (Wave 2) ----------------------------------------------


@dataclass(frozen=True)
class EventNames:
    """Known event names for one project, keyed by an opaque caller string."""

    project: str
    names: tuple[str, ...]


@dataclass(frozen=True)
class EventTargetMatch:
    project: str
    name: str
    method: str  # "exact" | "casefold" | "normalized"


@dataclass(frozen=True)
class EventAmbiguity:
    project: str
    candidates: tuple[str, ...]


@dataclass(frozen=True)
class EventTargetResolution:
    target: str
    matches: tuple[EventTargetMatch, ...]
    ambiguous: tuple[EventAmbiguity, ...]


def resolve_event_target(
    target: str,
    projects: Sequence[EventNames],
) -> EventTargetResolution:
    """Match one event name (or a phrase containing it) against each project.

    ``exact`` beats ``casefold`` beats ``normalized``. Within a rung, more than
    one distinct name is reported as ambiguous instead of picking one.
    """
    raw = target.strip()
    query_tokens = normalize_tokens(raw)
    matches: list[EventTargetMatch] = []
    ambiguous: list[EventAmbiguity] = []

    for project in projects:
        names = tuple(sorted(project.names))
        if not names:
            continue

        if raw in names:
            matches.append(EventTargetMatch(project.project, raw, "exact"))
            continue

        folded = raw.casefold()
        folded_hits = [name for name in names if name.casefold() == folded]
        if len(folded_hits) == 1:
            matches.append(EventTargetMatch(project.project, folded_hits[0], "casefold"))
            continue
        if len(folded_hits) > 1:
            ambiguous.append(EventAmbiguity(project.project, tuple(folded_hits)))
            continue

        hits = [
            name
            for name in names
            if query_tokens and _is_contiguous_subsequence(normalize_tokens(name), query_tokens)
        ]
        if not hits:
            continue
        longest = max(len(normalize_tokens(name)) for name in hits)
        winners = [name for name in hits if len(normalize_tokens(name)) == longest]
        if len(winners) == 1:
            matches.append(EventTargetMatch(project.project, winners[0], "normalized"))
        else:
            ambiguous.append(EventAmbiguity(project.project, tuple(sorted(winners))))

    return EventTargetResolution(
        target=raw,
        matches=tuple(matches),
        ambiguous=tuple(ambiguous),
    )


def _is_contiguous_subsequence(needle: tuple[str, ...], haystack: tuple[str, ...]) -> bool:
    """True when ``needle`` appears as adjacent tokens inside ``haystack``."""
    if not needle or len(needle) > len(haystack):
        return False
    span = len(needle)
    for start in range(0, len(haystack) - span + 1):
        if haystack[start : start + span] == needle:
            return True
    return False
