"""Pinned static vector backend for the query layer (Wave 3).

`model2vec` ships with the package: semantic retrieval is on by default and only
its weights need provisioning. Importing this module never imports `model2vec`
and never touches the network; only :func:`load_encoder` does, and only when the
semantic path actually runs. `rhumb --warmup` runs that load explicitly so the
download happens at a predictable time instead of mid-query.

The model id, revision, and `model2vec` version are pinned so one source tree
produces the same vectors on every machine. A `--model` override is allowed but
is recorded as unpinned in the envelope instead of pretending it is reproducible.
"""

from __future__ import annotations

import importlib.util
from dataclasses import dataclass
from typing import Protocol, Sequence

MODEL_NAME = "minishlab/potion-code-16M-v2"
MODEL_REVISION = "e9d2a44ca6a05ac6685f3b23709ea57eb7352d5b"
MODEL2VEC_VERSION = "0.10.0"

#: Why retrieval ran lexical-only. These are the *reasons* half of the envelope's
#: ``capabilities[semantic_search]`` row; the ``status`` half stays ``used``
#: (lexical retrieval did run) or ``skipped`` (no retrieval at all).
NOTE_EXTRA_MISSING = "model2vec not installed"
NOTE_WEIGHTS_MISSING = "model weights unavailable"
NOTE_DISABLED = "vectors disabled (--no-vectors)"


class Encoder(Protocol):
    """Anything that turns text into vectors; tests use a fake implementation."""

    def encode(self, texts: Sequence[str]) -> list[list[float]]: ...


class ModelUnavailable(RuntimeError):
    """The vector backend cannot run; the caller decides fallback vs error."""


class ModelNotInstalled(ModelUnavailable):
    """The `query` extra is absent. The only case that may fall back silently."""


@dataclass(frozen=True)
class EncoderInfo:
    name: str
    revision: str
    model2vec: str = MODEL2VEC_VERSION

    def payload(self) -> dict[str, str]:
        return {
            "name": self.name,
            "revision": self.revision,
            "model2vec": self.model2vec,
        }


class _Model2VecEncoder:
    def __init__(self, model: object) -> None:
        self._model = model

    def encode(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        vectors = self._model.encode(list(texts), show_progress_bar=False)
        return [list(map(float, row)) for row in vectors]


def model2vec_installed() -> bool:
    """True when the `model2vec` package is importable (a stripped install is not)."""
    return importlib.util.find_spec("model2vec") is not None


#: Loading the static model costs ~0.9 s; an MCP server calls locate repeatedly
#: in one process. Cache by identity of what was requested. A race can load
#: twice, which is harmless (both instances are read-only).
_ENCODER_CACHE: dict[tuple[str, bool], tuple[Encoder, EncoderInfo]] = {}


def load_encoder(
    model_name: str = MODEL_NAME,
    *,
    offline: bool = False,
) -> tuple[Encoder, EncoderInfo]:
    """Load the pinned static embedder.

    Raises :class:`ModelUnavailable` for every failure mode; callers map that to
    either a lexical fallback (import missing) or a fatal error (weights).
    """
    cache_key = (model_name, offline)
    cached = _ENCODER_CACHE.get(cache_key)
    if cached is not None:
        return cached

    if not model2vec_installed():
        raise ModelNotInstalled(
            "model2vec is not installed; reinstall rhumb "
            "(or run `uv sync`) to restore the default semantic backend"
        )

    import model2vec
    from huggingface_hub import snapshot_download
    from model2vec import StaticModel

    installed_version = getattr(model2vec, "__version__", MODEL2VEC_VERSION)
    revision = MODEL_REVISION if model_name == MODEL_NAME else ""
    try:
        snapshot = snapshot_download(
            repo_id=model_name,
            revision=revision or None,
            local_files_only=offline,
        )
        model = StaticModel.from_pretrained(snapshot)
    except Exception as exc:  # network, auth, corrupt weights, offline miss
        if offline:
            raise ModelUnavailable(
                f"model weights for {model_name} are not cached and --offline was "
                "passed; run once without --offline to download them"
            ) from exc
        raise ModelUnavailable(
            f"could not load the vector model {model_name}: {exc} "
            "(run `rhumb --warmup` once with network access to cache the weights)"
        ) from exc

    result = (
        _Model2VecEncoder(model),
        EncoderInfo(
            name=model_name,
            revision=revision or "unpinned",
            model2vec=installed_version,
        ),
    )
    _ENCODER_CACHE[cache_key] = result
    return result
