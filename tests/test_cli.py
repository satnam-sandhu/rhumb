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


def test_no_vectors_flag_reports_the_opt_out(
    react_app: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert (
        main([str(react_app), "--intent", "locate", "--query", "checkout", "--no-vectors"])
        == 0
    )

    payload = json.loads(capsys.readouterr().out)
    semantic = next(
        row for row in payload["capabilities"] if row["id"] == "semantic_search"
    )
    assert payload["backend"] == "lexical"
    assert semantic["reason"] == "lexical-only: vectors disabled (--no-vectors)"


def test_missing_weights_warn_on_stderr_and_keep_stdout_json(
    react_app: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from rhumb.query import locate as locate_mod

    monkeypatch.setattr(locate_mod, "model2vec_installed", lambda: True)

    def unavailable(*args: object, **kwargs: object) -> None:
        raise locate_mod.ModelUnavailable("weights are not cached")

    monkeypatch.setattr(locate_mod, "load_encoder", unavailable)

    assert main([str(react_app), "--intent", "locate", "--query", "checkout"]) == 0

    captured = capsys.readouterr()
    payload = json.loads(captured.out)  # stdout stays pure JSON
    assert payload["backend"] == "lexical"
    assert "warning: weights are not cached" in captured.err
    assert "warning:" not in captured.out


def test_warmup_provisions_without_a_project(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from rhumb.query import locate as locate_mod
    from rhumb.query.model import EncoderInfo

    monkeypatch.setattr(
        locate_mod,
        "load_encoder",
        lambda *args, **kwargs: (object(), EncoderInfo("fake-model", "test")),
    )

    assert main(["--warmup"]) == 0

    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload["status"] == "ready"
    assert payload["model"]["name"] == "fake-model"
    assert payload["documents"] is None
    assert payload["projects"] == []


def test_warmup_with_a_path_builds_the_project_cache(
    tmp_path: Path,
    react_app: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from rhumb.query import cache as cache_mod
    from rhumb.query import locate as locate_mod
    from rhumb.query.model import EncoderInfo
    from tests.test_query_wave3 import FakeEncoder

    monkeypatch.setattr(cache_mod, "cache_root", lambda: tmp_path / "cache")
    monkeypatch.setattr(locate_mod, "model2vec_installed", lambda: True)
    monkeypatch.setattr(
        locate_mod,
        "load_encoder",
        lambda *args, **kwargs: (FakeEncoder(), EncoderInfo("fake-model", "test")),
    )

    assert main([str(react_app), "--warmup", "--offline"]) == 0

    payload = json.loads(capsys.readouterr().out)
    assert payload["documents"] and payload["documents"] > 0
    assert payload["projects"] == ["."]


def test_warmup_rejects_query_flags(react_app: Path) -> None:
    with pytest.raises(SystemExit) as excinfo:
        main([str(react_app), "--warmup", "--query", "what leads to /checkout?"])

    assert excinfo.value.code == 2


def test_warmup_reports_a_provisioning_failure(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from rhumb.query import locate as locate_mod

    def unavailable(*args: object, **kwargs: object) -> None:
        raise locate_mod.ModelUnavailable("weights are not cached")

    monkeypatch.setattr(locate_mod, "load_encoder", unavailable)

    assert main(["--warmup", "--offline"]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Error: weights are not cached" in captured.err
