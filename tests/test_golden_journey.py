"""Wave 0 regression armour: freeze the current ``--journey`` contract.

These goldens are the safety net for every later wave. If a change here is
intentional, regenerate with ``RHUMB_UPDATE_GOLDEN=1 uv run pytest
tests/test_golden_journey.py`` and review the diff before committing.

Golden files hold expected *outputs* only; fixture apps are written inline via
``tests/app_fixtures.py`` under pytest ``tmp_path``.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from rhumb.cli import main
from tests.app_fixtures import FIXTURES

GOLDEN_DIR = Path(__file__).parent / "golden" / "journey"


def scrub(value: Any, tmp: Path) -> Any:
    """Replace machine-specific temp paths so goldens are portable."""
    needles = {str(tmp), tmp.as_posix()}
    if isinstance(value, str):
        for needle in needles:
            value = value.replace(needle, "<TMP>")
        return value
    if isinstance(value, list):
        return [scrub(item, tmp) for item in value]
    if isinstance(value, dict):
        return {key: scrub(item, tmp) for key, item in value.items()}
    return value


def journey_output(app: Path, capsys: pytest.CaptureFixture[str]) -> tuple[str, dict[str, Any]]:
    assert main([str(app), "--journey"]) == 0
    out = capsys.readouterr().out
    # stdout must be exactly one JSON document
    return out, json.loads(out)


@pytest.mark.parametrize("name", sorted(FIXTURES))
def test_journey_matches_golden(
    name: str,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    app = FIXTURES[name](tmp_path)
    out, payload = journey_output(app, capsys)
    payload = scrub(payload, tmp_path)

    golden_path = GOLDEN_DIR / f"{name}.json"
    if os.environ.get("RHUMB_UPDATE_GOLDEN") == "1":
        golden_path.parent.mkdir(parents=True, exist_ok=True)
        golden_path.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

    assert golden_path.exists(), f"missing golden: {golden_path}"
    golden = json.loads(golden_path.read_text(encoding="utf-8"))
    assert payload == golden

    # Same input, same bytes.
    second_out, _ = journey_output(app, capsys)
    assert second_out == out


@pytest.mark.parametrize("name", sorted(FIXTURES))
def test_journey_envelope_shape(
    name: str,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    app = FIXTURES[name](tmp_path)
    _, payload = journey_output(app, capsys)

    assert list(payload) == ["projects"]
    assert len(payload["projects"]) == 1
    project = payload["projects"][0]
    assert set(project) == {"framework", "root", "ends", "gaps"}
    assert project["root"] == "app"
    for end, paths in project["ends"].items():
        assert end.startswith("/")
        for steps in paths:
            assert isinstance(steps, list) and len(steps) >= 2
            assert steps[-1] == end
    for gap in project["gaps"]:
        assert set(gap) <= {"message", "confidence", "source_file", "source_line"}
        assert isinstance(gap["message"], str)


def test_react_gap_is_reported_not_guessed(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """An unresolved nav target must surface as a gap, never as an edge/end."""
    app = FIXTURES["react_router"](tmp_path)
    _, payload = journey_output(app, capsys)
    project = payload["projects"][0]

    assert "/legacy" not in project["ends"]
    gaps = [gap for gap in project["gaps"] if "/legacy" in gap["message"]]
    assert len(gaps) == 1
    assert gaps[0]["confidence"] == "medium"
    assert gaps[0]["source_file"] == "src/layout/Sidebar.tsx"


def test_ends_only_contain_reachable_routes(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """``/signin`` is a route but not reachable from the default start."""
    app = FIXTURES["react_router"](tmp_path)
    _, payload = journey_output(app, capsys)
    ends = payload["projects"][0]["ends"]

    assert ends["/checkout"] == [["/", "/cart", "/checkout"]]
    assert ends["/cart"] == [["/", "/cart"]]
    assert "/signin" not in ends
