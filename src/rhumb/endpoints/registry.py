"""Endpoint extractor registry (parallel to ``journeys.registry``).

A detected Python framework with no registered extractor becomes a gap in the
CLI output, never a silent skip.
"""

from __future__ import annotations

from pathlib import Path
from typing import Protocol, Sequence

from rhumb.endpoints.django import DjangoEndpoints
from rhumb.endpoints.python_web import FastAPIEndpoints, FlaskEndpoints
from rhumb.endpoints.types import EndpointGraph


class EndpointExtractor(Protocol):
    framework: str

    def extract(self, project_dir: Path, files: Sequence[Path]) -> EndpointGraph: ...


EXTRACTORS: dict[str, EndpointExtractor] = {
    "fastapi": FastAPIEndpoints(),
    "flask": FlaskEndpoints(),
    "django": DjangoEndpoints(),
}


def get_endpoint_extractor(framework: str) -> EndpointExtractor | None:
    return EXTRACTORS.get(framework)
