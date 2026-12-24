"""Rhumb agent bundle (``rhumb.agent.v1``).

Emits deterministic mappings, code chunks, and local pinned-model embeddings
for agent consumption. Nothing here reaches the network or accepts embedding
credentials; encoder loading goes through :mod:`rhumb.query.model`.
"""

from rhumb.bundle.core import (
    OUTPUT_FILES,
    BundleError,
    build_agent_bundle,
)

__all__ = ["BundleError", "OUTPUT_FILES", "build_agent_bundle"]
