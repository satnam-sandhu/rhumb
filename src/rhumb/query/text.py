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


#: Words that describe the *question*, not the thing asked about. Removing them
#: keeps "my activation event is user paying" close to the event document text
#: instead of pulling the embedding toward "activation"/"event".
_QUESTION_WORDS = frozenset(
    {
        "a",
        "an",
        "activation",
        "all",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "do",
        "does",
        "event",
        "events",
        "find",
        "for",
        "from",
        "how",
        "in",
        "is",
        "it",
        "me",
        "my",
        "of",
        "on",
        "or",
        "our",
        "route",
        "routes",
        "screen",
        "screens",
        "show",
        "that",
        "the",
        "this",
        "to",
        "tracked",
        "url",
        "user",
        "users",
        "what",
        "where",
        "which",
        "who",
        "with",
    }
)


#: Small, deterministic domain lexicon. These are query expansions, not
#: generated text: every added token is a fixed constant in this table.
_QUERY_EXPANSIONS = {
    "buy": "purchase",
    "buys": "purchase",
    "bought": "purchase",
    "buying": "purchase",
    "boot": "start",
    "boots": "start",
    "launch": "start",
    "login": "signin",
    "sign": "signin",
    "signin": "signin",
    "signup": "signin",
}


def search_text(value: str) -> str:
    """Query text with question words removed, for scoring only.

    Falls back to the normalized original when every token is a question word,
    so a query like "where is" still produces a (useless but stable) search.
    """
    tokens = normalize_tokens(value)
    kept = tuple(token for token in tokens if token not in _QUESTION_WORDS)
    if not kept:
        return normalize_text(value)
    expanded = list(kept)
    for token in kept:
        canonical = _QUERY_EXPANSIONS.get(token)
        if canonical and canonical not in expanded:
            expanded.append(canonical)
    return " ".join(expanded)
