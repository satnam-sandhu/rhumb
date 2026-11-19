"""Pure text normalization shared by target matching (Wave 2) and retrieval (Wave 3).

One normalizer, used for both documents and queries, so a name and the words a
human types about it land in the same token space. No model, no vocabulary, no
threshold: callers compare tokens, they do not score them.
"""

from __future__ import annotations

import re

#: ``paymentCompleted`` -> ``payment Completed`` and ``HTTPServer`` -> ``HTTP Server``.
_CAMEL_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_ACRONYM_BOUNDARY = re.compile(r"(?<=[A-Z])(?=[A-Z][a-z])")
#: Everything that is not a letter or digit is a separator (``_``, ``-``, ``/``, ``.``).
_SEPARATOR = re.compile(r"[^a-z0-9]+")


def normalize_text(value: str) -> str:
    """Lowercase, split camel/kebab/snake, strip punctuation, collapse spaces."""
    spaced = _CAMEL_BOUNDARY.sub(" ", value)
    spaced = _ACRONYM_BOUNDARY.sub(" ", spaced)
    return " ".join(_SEPARATOR.sub(" ", spaced.lower()).split())


def normalize_tokens(value: str) -> tuple[str, ...]:
    """``normalize_text`` as a token tuple; empty input yields ``()``."""
    normalized = normalize_text(value)
    return tuple(normalized.split()) if normalized else ()
