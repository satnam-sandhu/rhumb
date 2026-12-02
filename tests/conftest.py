"""Shared test setup.

The suite never downloads model weights or reaches the network. Semantic
retrieval is installed by default, so without this guard every locate test would
try to fetch the pinned encoder on first use. Tests that exercise the vector
half opt in through ``tests.test_query_wave3.fake_model`` (applied after this
autouse fixture, so it wins), and the acceptance gate
(``RHUMB_RUN_EVAL=1``) is exempt because it exists to run the real model.
"""

from __future__ import annotations

import os

import pytest

from rhumb.query import locate as locate_mod


@pytest.fixture(autouse=True)
def _no_live_model(monkeypatch: pytest.MonkeyPatch) -> None:
    if os.environ.get("RHUMB_RUN_EVAL") == "1":
        return
    monkeypatch.setattr(locate_mod, "model2vec_installed", lambda: False)
