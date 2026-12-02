"""Path normalization for backend endpoints.

One normalizer for every framework, so a Django ``<int:pk>``, a Flask
``<int:pk>`` and a FastAPI ``{pk}`` all become the same canonical
``/{pk}``. That is what makes cross-framework (and later client→endpoint)
matching possible; it is not a formatter.

Rules:
- parameter markers become ``{name}``;
- ``^``/``$`` anchors and duplicate slashes are dropped;
- every path is absolute and has no trailing slash except ``/`` itself.
"""

from __future__ import annotations

import re
from typing import Iterable

_PARAM_PATTERNS = (
    # Django re_path named groups first: (?P<pk>[0-9]+) — before the angle
    # pattern below, which would otherwise match the inner ``<pk>``.
    re.compile(r"\(\?P<([A-Za-z_]\w*)>[^)]*\)"),
    # Flask / Django converters: <int:pk>, <path:rest>, <pk>
    re.compile(r"<(?:[^:<>]+:)?([A-Za-z_]\w*)>"),
    # FastAPI: {pk}, {pk:int}
    re.compile(r"\{([A-Za-z_]\w*)(?::[^{}]*)?\}"),
)


def canonical_path(value: str) -> str:
    """Normalize one route pattern into the shared endpoint form."""
    text = value.strip()
    for pattern in _PARAM_PATTERNS:
        text = pattern.sub(lambda match: "{" + match.group(1) + "}", text)
    if text.startswith("^"):
        text = text[1:]
    if text.endswith("$"):
        text = text[:-1]
    return join_paths(text)


def join_paths(*parts: str) -> str:
    """Join prefixes and route patterns into one canonical absolute path."""
    merged = ""
    for part in parts:
        if not part:
            continue
        piece = part.strip()
        if not piece:
            continue
        if not piece.startswith("/"):
            piece = "/" + piece
        merged = merged.rstrip("/") + piece
    merged = re.sub(r"/{2,}", "/", merged)
    if not merged.startswith("/"):
        merged = "/" + merged
    if merged != "/":
        merged = merged.rstrip("/")
    return merged


def normalize_methods(methods: Iterable[str]) -> tuple[str, ...]:
    """Uppercase, de-duplicate and sort HTTP verbs for deterministic output."""
    cleaned = {
        str(method).strip().upper()
        for method in methods
        if str(method).strip()
    }
    return tuple(sorted(cleaned))
