"""Deterministic, token-bounded line chunking for the agent bundle.

The pinned static encoder truncates its tokenizer at 512 tokens.  Fixed 120-line
windows routinely exceed that and would silently embed only the top of a chunk.
Windows here are whole-line ranges sized to a token budget (default 384) with a
whole-line overlap (default 64), so ``chunk_text`` and the embedded text agree.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Callable

DEFAULT_CHUNK_TOKENS = 384
DEFAULT_OVERLAP_TOKENS = 64
MODEL_CONTEXT_TOKENS = 512


class LineTooLong(ValueError):
    """Deprecated: oversized lines are now emitted as flagged single-line chunks."""


@dataclass(frozen=True)
class TextChunk:
    start_line: int  # 1-based inclusive
    end_line: int  # 1-based inclusive
    chunk_text: str
    oversized: bool = False

    def content_hash(self, file_path: str) -> str:
        payload = f"{file_path}:{self.start_line}:{self.end_line}\n{self.chunk_text}"
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def chunk_id(self, file_path: str) -> str:
        return "chunk:" + self.content_hash(file_path)


def language_for_path(path: str) -> str:
    suffix = PurePosixPath(path).suffix.lower().lstrip(".")
    if suffix in {"ts", "tsx", "js", "jsx", "vue", "svelte", "py", "go", "rb", "java"}:
        return suffix
    return "other"


def line_token_counts(
    lines: list[str], count_tokens: Callable[[str], int]
) -> list[int]:
    return [max(0, int(count_tokens(line))) if line.strip() else 0 for line in lines]


def chunk_source(
    text: str,
    *,
    count_tokens: Callable[[str], int],
    max_tokens: int = DEFAULT_CHUNK_TOKENS,
    overlap_tokens: int = DEFAULT_OVERLAP_TOKENS,
    context_limit: int = MODEL_CONTEXT_TOKENS,
) -> list[TextChunk]:
    """Split source into whole-line windows under a token budget.

    A single line larger than the encoder context is emitted as its own
    one-line chunk marked ``oversized``; callers surface a warning instead of
    dropping the whole file or silently ignoring the line.
    """
    if max_tokens <= 0:
        raise ValueError("max_tokens must be positive")
    if overlap_tokens < 0 or overlap_tokens >= max_tokens:
        raise ValueError("overlap_tokens must be in [0, max_tokens)")

    lines = text.splitlines()
    if not lines:
        return []
    line_costs = line_token_counts(lines, count_tokens)

    chunks: list[TextChunk] = []
    start = 0
    total = len(lines)

    while start < total:
        end = start
        used = 0
        while end < total:
            cost = line_costs[end] + (1 if end > start else 0)
            if end > start and used + cost > max_tokens:
                break
            used += cost
            end += 1
        if end == start:
            end = start + 1

        chunk_text = "\n".join(lines[start:end])
        if chunk_text.strip():
            oversized = any(
                cost > context_limit for cost in line_costs[start:end]
            )
            chunks.append(
                TextChunk(
                    start_line=start + 1,
                    end_line=end,
                    chunk_text=chunk_text,
                    oversized=oversized,
                )
            )

        if end >= total:
            break

        # Overlap by whole trailing lines within the overlap budget, always
        # advancing so a tiny window cannot loop forever.
        new_start = end
        carried = 0
        for index in range(end - 1, start, -1):
            cost = line_costs[index] + (1 if carried else 0)
            if carried + cost > overlap_tokens:
                break
            carried += cost
            new_start = index
        if new_start <= start:
            new_start = start + 1
        start = min(new_start, end)

    return chunks
