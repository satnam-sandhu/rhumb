"""Hybrid retrieval: char n-gram TF-IDF + static vectors, fused by RRF.

The lexical half has no dependencies and tolerates typos ("chekout"); the vector
half adds semantics ("paying" -> "payment_completed") using the pinned `model2vec`
model that ships with rhumb. A result passes the per-kind absolute gate if
*either* measure clears its own calibrated threshold. Fusion decides order; the
gate decides admission — the gate is never lowered to fill ``top_k``.
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass
from difflib import SequenceMatcher
from typing import Iterable, Mapping, Sequence

from rhumb.query.documents import Document
from rhumb.query.model import Encoder
from rhumb.query.text import normalize_text, normalize_tokens, search_text

RRF_K = 60

#: Calibrated against the acceptance set; see scripts/calibrate_relevance.py.
#: Vector thresholds are cosine similarities from the pinned model.
DEFAULT_MIN_RELEVANCE: dict[str, float] = {
    "event": 0.28,
    "route": 0.30,
    "file": 0.30,
    "gap": 0.30,
    "framework": 0.35,
}

#: Lexical thresholds use char n-gram cosine, a different scale from vectors.
LEXICAL_MIN_RELEVANCE: dict[str, float] = {
    "event": 0.50,
    "route": 0.60,
    "file": 0.26,
    "gap": 0.48,
    "framework": 0.55,
}

_FALLBACK_VECTOR = 0.35
_FALLBACK_LEXICAL = 0.55
_GRAM_SIZES = (3, 4, 5)


@dataclass(frozen=True)
class Hit:
    document: Document
    lexical: float
    vector: float | None
    lexical_rank: int | None
    vector_rank: int | None
    rrf: float
    score: float
    relevance: float

    def match_payload(self) -> dict[str, object]:
        return {
            "lexical_rank": self.lexical_rank,
            "vector_rank": self.vector_rank,
            "rrf": round(self.rrf, 6),
        }


def _grams(text: str) -> dict[str, int]:
    normalized = f" {normalize_text(text)} "
    counts: dict[str, int] = {}
    for size in _GRAM_SIZES:
        for start in range(0, max(0, len(normalized) - size + 1)):
            gram = normalized[start : start + size]
            counts[gram] = counts.get(gram, 0) + 1
    return counts


def _normalized_weights(counts: Mapping[str, int], idf: Mapping[str, float]) -> dict[str, float]:
    weights = {
        gram: (1.0 + math.log(count)) * idf.get(gram, 0.0)
        for gram, count in counts.items()
        if count > 0
    }
    norm = math.sqrt(sum(value * value for value in weights.values())) or 1.0
    return {gram: value / norm for gram, value in weights.items()}


class HybridIndex:
    """Immutable index over one project's documents."""

    def __init__(
        self,
        documents: Sequence[Document],
        *,
        encoder: Encoder | None = None,
        vectors: Sequence[Sequence[float]] | None = None,
    ) -> None:
        self.documents: tuple[Document, ...] = tuple(documents)
        self._positions: dict[str, int] = {
            document.doc_id: index for index, document in enumerate(self.documents)
        }
        self.vector_available = encoder is not None and vectors is not None

        gram_counts = [_grams(document.text) for document in self.documents]
        document_frequency: dict[str, int] = defaultdict(int)
        for counts in gram_counts:
            for gram in counts:
                document_frequency[gram] += 1
        total = len(self.documents)
        self._idf = {
            gram: math.log((total + 1) / (frequency + 1)) + 1.0
            for gram, frequency in document_frequency.items()
        }

        self._postings: dict[str, list[tuple[int, float]]] = defaultdict(list)
        for position, counts in enumerate(gram_counts):
            for gram, weight in _normalized_weights(counts, self._idf).items():
                self._postings[gram].append((position, weight))

        # Token evidence for the file lexical guard. Built from title + text so
        # a path-only match stays admissible.
        self._doc_tokens: tuple[frozenset[str], ...] = tuple(
            frozenset(normalize_tokens(f"{document.title} {document.text}"))
            for document in self.documents
        )

        # Titles are the strongest identifier ("/checkout", "payment_completed",
        # "src/pages/Checkout.tsx"). Score them separately so a short, precise
        # title is not diluted by a long document body.
        title_counts = [_grams(document.title) for document in self.documents]
        title_frequency: dict[str, int] = defaultdict(int)
        for counts in title_counts:
            for gram in counts:
                title_frequency[gram] += 1
        self._title_idf = {
            gram: math.log((total + 1) / (frequency + 1)) + 1.0
            for gram, frequency in title_frequency.items()
        }
        self._title_postings: dict[str, list[tuple[int, float]]] = defaultdict(list)
        for position, counts in enumerate(title_counts):
            for gram, weight in _normalized_weights(counts, self._title_idf).items():
                self._title_postings[gram].append((position, weight))

        self._vectors: list[list[float]] | None = None
        if vectors is not None:
            self._vectors = [_l2(list(map(float, row))) for row in vectors]

    # -- construction helpers ------------------------------------------------

    @classmethod
    def build(cls, documents: Sequence[Document], encoder: Encoder | None = None) -> "HybridIndex":
        vectors = None
        if encoder is not None and documents:
            vectors = encoder.encode([document.text for document in documents])
        return cls(documents, encoder=encoder, vectors=vectors)

    # -- search --------------------------------------------------------------

    def search(
        self,
        query: str,
        *,
        kinds: Sequence[str] | None = None,
        min_relevance: float | None = None,
        top_k: int = 5,
        per_kind: bool = False,
        q_vector: Sequence[float] | None = None,
    ) -> list[Hit]:
        allowed = {document.doc_id for document in self.documents if _kind_allowed(document, kinds)}
        # Evidence uses the raw query tokens: `search_text` drops kind nouns and
        # adds synonyms for scoring, but "event" is meaningful evidence for a file
        # lookup. Scoring still uses `search_text`.
        query_tokens = frozenset(normalize_tokens(query))
        scores = self._lexical_scores(query)
        lexical = {position: value for position, value in scores.items() if self.documents[position].doc_id in allowed}

        if self._vectors is not None and q_vector is not None:
            vector = {
                position: _dot(_l2(list(map(float, q_vector))), self._vectors[position])
                for position in lexical
            }
        else:
            vector = {}

        lexical_rank = _ranks(lexical, self.documents)
        vector_rank = _ranks(vector, self.documents)

        hits: list[Hit] = []
        for position in sorted(set(lexical) | set(vector)):
            document = self.documents[position]
            lex = lexical.get(position, 0.0)
            vec = vector.get(position)
            lex_rank = lexical_rank.get(position)
            vec_rank = vector_rank.get(position)
            rrf = 0.0
            if lex_rank is not None:
                rrf += 1.0 / (RRF_K + lex_rank)
            if vec_rank is not None:
                rrf += 1.0 / (RRF_K + vec_rank)
            relevance = max([lex] + ([vec] if vec is not None else []))
            if not _admitted(
                document.kind,
                lex,
                vec,
                min_relevance,
                query_tokens,
                self._doc_tokens[position],
            ):
                continue
            hits.append(
                Hit(
                    document=document,
                    lexical=lex,
                    vector=vec,
                    lexical_rank=lex_rank,
                    vector_rank=vec_rank,
                    rrf=rrf,
                    score=0.0,
                    relevance=relevance,
                )
            )

        hits.sort(
            key=lambda hit: (
                -hit.rrf,
                hit.document.kind,
                hit.document.project_root,
                hit.document.title,
                hit.document.doc_id,
            )
        )
        best = hits[0].rrf if hits else 0.0
        hits = [
            Hit(
                document=hit.document,
                lexical=hit.lexical,
                vector=hit.vector,
                lexical_rank=hit.lexical_rank,
                vector_rank=hit.vector_rank,
                rrf=hit.rrf,
                score=round(hit.rrf / best, 4) if best else 0.0,
                relevance=round(hit.relevance, 4),
            )
            for hit in hits
        ]

        if not per_kind:
            return hits[:top_k]

        grouped: dict[str, list[Hit]] = defaultdict(list)
        for hit in hits:
            grouped[hit.document.kind].append(hit)
        selected: list[Hit] = []
        for kind in sorted({hit.document.kind for hit in hits}):
            selected.extend(grouped[kind][:top_k])
        selected.sort(
            key=lambda hit: (
                -hit.rrf,
                hit.document.kind,
                hit.document.project_root,
                hit.document.title,
                hit.document.doc_id,
            )
        )
        return selected

    def encode_query(self, encoder: Encoder | None, query: str) -> Sequence[float] | None:
        if encoder is None or self._vectors is None:
            return None
        vectors = encoder.encode([query])
        return vectors[0] if vectors else None

    def _lexical_scores(self, query: str) -> dict[int, float]:
        text = search_text(query) or query
        body = self._score_with(text, self._idf, self._postings)
        title = self._score_with(text, self._title_idf, self._title_postings)
        return {
            position: max(body.get(position, 0.0), title.get(position, 0.0))
            for position in set(body) | set(title)
        }

    @staticmethod
    def _score_with(
        text: str,
        idf: Mapping[str, float],
        postings: Mapping[str, list[tuple[int, float]]],
    ) -> dict[int, float]:
        weights = _normalized_weights(_grams(text), idf)
        scores: dict[int, float] = defaultdict(float)
        for gram, weight in weights.items():
            for position, doc_weight in postings.get(gram, ()):
                scores[position] += weight * doc_weight
        return dict(scores)


def _kind_allowed(document: Document, kinds: Sequence[str] | None) -> bool:
    return kinds is None or document.kind in set(kinds)


def _ranks(scores: Mapping[int, float], documents: Sequence[Document]) -> dict[int, int]:
    ordered = sorted(
        (position for position, value in scores.items() if value > 0),
        key=lambda position: (-scores[position], documents[position].doc_id),
    )
    return {position: rank for rank, position in enumerate(ordered, start=1)}


def _admitted(
    kind: str,
    lexical: float,
    vector: float | None,
    override: float | None,
    query_tokens: frozenset[str],
    doc_tokens: frozenset[str],
) -> bool:
    if override is not None:
        candidates = [lexical] + ([vector] if vector is not None else [])
        return max(candidates) >= override
    vector_threshold = DEFAULT_MIN_RELEVANCE.get(kind, _FALLBACK_VECTOR)
    lexical_threshold = LEXICAL_MIN_RELEVANCE.get(kind, _FALLBACK_LEXICAL)
    vector_ok = vector is not None and vector >= vector_threshold
    lexical_ok = lexical >= lexical_threshold
    if kind == "file" and not _token_evidence(query_tokens, doc_tokens):
        # Character n-gram cosine (and static vectors) can collide across
        # unrelated words ("kubernetes deployment" vs a demo route file).
        # File lookup is path/symbol lookup: require one shared token (exact or
        # typo-level fuzzy). Vector-only file hits with no token are not evidence.
        return False
    return vector_ok or lexical_ok


def _token_evidence(
    query_tokens: frozenset[str],
    doc_tokens: frozenset[str],
) -> bool:
    if not query_tokens or not doc_tokens:
        return False
    for query_token in query_tokens:
        if query_token in doc_tokens:
            return True
        if len(query_token) < 4:
            continue
        for doc_token in doc_tokens:
            if len(doc_token) < 4:
                continue
            if query_token.startswith(doc_token) or doc_token.startswith(query_token):
                # `event`/`events` is morphological; `marketing`/`market` is not.
                # A long prefix match is too weak to be file-lookup evidence.
                if abs(len(query_token) - len(doc_token)) >= 2:
                    continue
            if SequenceMatcher(None, query_token, doc_token).ratio() >= 0.8:
                return True
    return False


def effective_min_relevance(
    kinds: Iterable[str],
    *,
    override: float | None,
    vector_available: bool,
) -> dict[str, object] | float:
    """The exact value reported in ``filters.min_relevance``."""
    if override is not None:
        return override
    payload: dict[str, object] = {}
    for kind in sorted(set(kinds)):
        payload[kind] = {
            "vector": DEFAULT_MIN_RELEVANCE.get(kind, _FALLBACK_VECTOR) if vector_available else None,
            "lexical": LEXICAL_MIN_RELEVANCE.get(kind, _FALLBACK_LEXICAL),
        }
    return payload


def _l2(values: list[float]) -> list[float]:
    norm = math.sqrt(sum(value * value for value in values)) or 1.0
    return [value / norm for value in values]


def _dot(left: Sequence[float], right: Sequence[float]) -> float:
    if len(left) != len(right):
        return 0.0
    return sum(a * b for a, b in zip(left, right))
