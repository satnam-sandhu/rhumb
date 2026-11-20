"""CLI-level contracts: stdout purity and exit behaviour."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from rhumb.cli import main
from tests.app_fixtures import write_react_app


@pytest.fixture()
def react_app(tmp_path: Path) -> Path:
    return write_react_app(tmp_path)


def test_verbose_journey_stdout_is_pure_json(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """``-v`` diagnostics belong on stderr; stdout must stay pipeable JSON."""
    app = write_react_app(tmp_path)

    assert main([str(app), "--journey"]) == 0
    plain = capsys.readouterr()

    assert main([str(app), "--journey", "-v"]) == 0
    verbose = capsys.readouterr()

    payload = json.loads(verbose.out)  # would raise if diagnostics leaked
    assert payload == json.loads(plain.out)
    assert "Projects found" in verbose.err
    assert "Projects found" not in verbose.out


def test_missing_mode_is_usage_error(tmp_path: Path) -> None:
    app = write_react_app(tmp_path)

    with pytest.raises(SystemExit) as excinfo:
        main([str(app)])

    assert excinfo.value.code == 2


def test_unknown_path_exits_one(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    missing = tmp_path / "nope"

    assert main([str(missing), "--journey"]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Path does not exist" in captured.err


# --------------------------------------------------------------------------
# query mode
# --------------------------------------------------------------------------


def test_query_json_mode(react_app: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main([str(react_app), "--query", "what leads to /checkout?"]) == 0

    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload["mode"] == "query"
    assert payload["answer"]["subject"]["route"] == "/checkout"
    assert payload["answer"]["path_count"] >= 1


def test_query_text_mode(react_app: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main([str(react_app), "--query", "what leads to /checkout?", "--format", "text"]) == 0

    text = capsys.readouterr().out
    assert text.startswith("Query: what leads to /checkout?")
    assert "1. " in text
    assert "Use --format json for the full envelope." in text


def test_query_target_only(react_app: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main([str(react_app), "--target", "/checkout"]) == 0

    payload = json.loads(capsys.readouterr().out)
    assert payload["query"] is None
    assert payload["intent"] == "funnel"


def test_fail_on_empty_exits_three(
    react_app: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main([str(react_app), "--query", "what leads to /nope", "--fail-on-empty"]) == 3

    payload = json.loads(capsys.readouterr().out)
    assert payload["unresolved"][0]["kind"] == "target_not_found"


def test_fail_on_empty_stays_zero_when_paths_exist(
    react_app: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main([str(react_app), "--target", "/checkout", "--fail-on-empty"]) == 0
    capsys.readouterr()


def test_scope_from_requires_from(react_app: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main([str(react_app), "--target", "/checkout", "--scope", "from"]) == 1

    captured = capsys.readouterr()
    assert "requires --from" in captured.err
    assert captured.out == ""


def test_scope_from_rejects_unknown_route(
    react_app: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    argv = [str(react_app), "--target", "/checkout", "--scope", "from", "--from", "/nope"]

    assert main(argv) == 1

    assert "not in any project route table" in capsys.readouterr().err


def test_query_and_journey_are_mutually_exclusive(react_app: Path) -> None:
    with pytest.raises(SystemExit) as excinfo:
        main([str(react_app), "--query", "what leads to /checkout?", "--journey"])

    assert excinfo.value.code == 2


def test_unavailable_intent_exits_zero(react_app: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main([str(react_app), "--intent", "impact"]) == 0

    payload = json.loads(capsys.readouterr().out)
    assert payload["answer"] is None
    assert payload["results"] == []
    assert payload["unresolved"][0]["kind"] == "capability"


def test_locate_without_query_exits_one(
    react_app: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main([str(react_app), "--intent", "locate"]) == 1

    assert "--intent locate needs --query TEXT" in capsys.readouterr().err


def test_locate_cli_returns_a_locate_answer(
    react_app: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main([str(react_app), "--query", "where is checkout?"]) == 0

    payload = json.loads(capsys.readouterr().out)
    assert payload["intent"] == "locate"
    assert payload["answer"]["kind"] == "locate"
    assert payload["answer"]["result_count"] > 0
    assert payload["results"][0]["kind"] in {"route", "file", "event", "gap", "framework"}


def test_invalid_top_k_exits_one(react_app: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main([str(react_app), "--target", "/checkout", "--top-k", "0"]) == 1

    assert "top_k must be >= 1" in capsys.readouterr().err


def test_query_without_route_target_answers_with_event_envelope(
    react_app: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """No route token is an event target, then a retrieval question.

    The fixture has no analytics and no matching route, so the answer is an
    explicit no-results row -- never `event_not_found` (Wave 3 replaced the
    exact-only miss with retrieval). Exit stays 0 unless `--fail-on-empty`.
    """
    assert main([str(react_app), "--query", "user paying"]) == 0

    payload = json.loads(capsys.readouterr().out)
    assert payload["results"] == []
    kinds = {row["kind"] for row in payload["unresolved"]}
    assert "event_not_found" not in kinds
    assert kinds & {"no_results", "no_results_incomplete"}


def test_fail_on_empty_exits_three_for_missing_event(
    react_app: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main([str(react_app), "--query", "nope_nope", "--fail-on-empty"]) == 3
    capsys.readouterr()


def test_verbose_query_keeps_stdout_json(
    react_app: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main([str(react_app), "--target", "/checkout", "-v"]) == 0

    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload["mode"] == "query"
    assert "Mode: query (verbose)" in captured.err
