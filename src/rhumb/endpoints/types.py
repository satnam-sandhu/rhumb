"""Shared endpoint contract for backend plugins.

An endpoint is ``METHODS /path`` plus the handler that served it. Backend routes
have no navigation edges, so they do *not* reuse ``journeys.types`` beyond
``Confidence``; pretending an endpoint is a ``RouteNode`` would let path
enumeration make claims it cannot support.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from rhumb.journeys.types import Confidence


@dataclass(frozen=True)
class EndpointNode:
    """One HTTP endpoint declared in a backend project."""

    #: Uppercase HTTP verbs. Empty when the framework does not encode methods at
    #: the route level (Django URLconf); absence is not "GET".
    methods: tuple[str, ...]
    path: str
    handler: str | None
    framework: str
    source_file: str
    source_line: int
    confidence: Confidence = Confidence.HIGH

    def to_dict(self) -> dict[str, Any]:
        return {
            "methods": list(self.methods),
            "path": self.path,
            "handler": self.handler,
            "framework": self.framework,
            "source_file": self.source_file,
            "source_line": self.source_line,
            "confidence": self.confidence.value,
        }


@dataclass(frozen=True)
class EndpointGap:
    """Something the extractor could not resolve — a gap, never a guess."""

    message: str
    source_file: str | None = None
    source_line: int | None = None
    confidence: Confidence = Confidence.MEDIUM

    def to_dict(self) -> dict[str, Any]:
        return {
            "message": self.message,
            "source_file": self.source_file,
            "source_line": self.source_line,
            "confidence": self.confidence.value,
        }


@dataclass(frozen=True)
class EndpointGraph:
    """Per-project, per-framework endpoint output."""

    framework: str
    project_root: Path
    endpoints: tuple[EndpointNode, ...] = ()
    gaps: tuple[EndpointGap, ...] = ()
    meta: dict[str, Any] = field(default_factory=dict)

    def to_dict(self, root: str) -> dict[str, Any]:
        return {
            "framework": self.framework,
            "root": root,
            "endpoints": [endpoint.to_dict() for endpoint in self.endpoints],
            "gaps": [gap.to_dict() for gap in self.gaps],
            "meta": dict(self.meta),
        }
