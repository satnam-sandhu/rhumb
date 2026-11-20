"""Wave 3 acceptance gate (real model, opt-in).

    RHUMB_RUN_EVAL=1 uv run pytest -m eval -q

Default CI never downloads the model and never runs this file's assertions.
"""

from __future__ import annotations

import os

import pytest

from tests.eval.run_eval import load, run, summarize

pytestmark = [
    pytest.mark.eval,
    pytest.mark.skipif(
        os.environ.get("RHUMB_RUN_EVAL") != "1",
        reason="set RHUMB_RUN_EVAL=1 and install rhumb[query] to run acceptance",
    ),
]


def test_acceptance_thresholds() -> None:
    summary = summarize(run(load("queries_acceptance.json")))

    assert summary["route"]["top1"] >= 0.7
    assert summary["route"]["top3"] >= 0.9
    assert summary["event"]["top1"] >= 0.7
    assert summary["event"]["top3"] >= 0.9
    assert summary["file"]["top3"] >= 0.8
    assert summary["false_positives"] == []


def test_calibration_and_acceptance_sets_do_not_overlap() -> None:
    calibration = {item["query"] for item in load("queries_calibration.json")}
    acceptance = {item["query"] for item in load("queries_acceptance.json")}

    assert not (calibration & acceptance)
