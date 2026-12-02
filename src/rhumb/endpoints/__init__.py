"""Python backend endpoint extraction (FastAPI, Flask, Django).

Parallel to ``rhumb.journeys``: plugins produce a framework-agnostic
``EndpointGraph``, and shared serialization shapes the CLI output. Nothing is
imported or executed — only ``ast`` parses the source.
"""

from rhumb.endpoints.extract import extract_endpoints
from rhumb.endpoints.registry import get_endpoint_extractor
from rhumb.endpoints.types import EndpointGap, EndpointGraph, EndpointNode

__all__ = [
    "extract_endpoints",
    "get_endpoint_extractor",
    "EndpointGraph",
    "EndpointNode",
    "EndpointGap",
]
