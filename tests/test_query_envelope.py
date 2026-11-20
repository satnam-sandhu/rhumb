"""Contract tests: the envelope validates, stays deterministic, and renders.

The schema under ``src/rhumb/query/schema/`` is the authoritative contract, so
these tests read it from the installed package rather than a repo-relative path.
"""

from __future__ import annotations

import copy
import json
from importlib import resources
from pathlib import Path

import jsonschema
import pytest

import rhumb
from rhumb.query import query_codebase, query_funnel
from rhumb.query.render import render
from tests.app_fixtures import write_react_app

# Reuse the synthetic-graph harness from the funnel tests: importing a test
# module is ugly, but duplicating the monkeypatch seam would be worse.
from tests.test_query_funnel import _edge, _graph, _route, _run


def _load_schema() -> dict:
    resource = resources.files("rhumb.query").joinpath(
        "schema", "query-envelope.v1.json"
    )
    return json.loads(resource.read_text(encoding="utf-8"))


SCHEMA = _load_schema()
VALIDATOR = jsonschema.Draft202012Validator(SCHEMA)


def assert_valid(payload: dict) -> None:
    errors = sorted(VALIDATOR.iter_errors(payload), key=lambda error: list(error.path))
    assert not errors, "\n".join(
        f"{list(error.path)}: {error.message}" for error in errors
    )


@pytest.fixture()
def react_app(tmp_path: Path) -> Path:
    return write_react_app(tmp_path)


def test_funnel_envelope_matches_schema(react_app: Path) -> None:
    payload = query_funnel(react_app, "/checkout")

    assert_valid(payload)
    assert payload["schema_version"] == "1"
    assert payload["rhumb_version"] == rhumb.__version__
    assert payload["backend"] == "journey_graph"
    assert payload["model"] is None
    assert payload["answer"]["subject"] == {"kind": "route", "route": "/checkout"}


def test_target_not_found_envelope_matches_schema(react_app: Path) -> None:
    payload = query_codebase(react_app, "what leads to /nope?")

    assert_valid(payload)
    assert payload["answer"] is None
    assert payload["results"] == []
    assert payload["counts"] == {}


def test_unavailable_intent_envelope_matches_schema(react_app: Path) -> None:
    payload = query_codebase(react_app, "what breaks if I change Checkout?")

    assert_valid(payload)
    assert payload["intent"] == "impact"
    assert payload["answer"] is None
    required = [row for row in payload["capabilities"] if row["required"]]
    assert required[0]["status"] == "unavailable"
    assert "Wave 5" in required[0]["reason"]
    assert payload["unresolved"][0]["kind"] == "capability"
    semantic = next(
        row for row in payload["capabilities"] if row["id"] == "semantic_search"
    )
    assert semantic["status"] == "skipped"
    assert semantic["reason"] == "no retrieval for this intent"


def test_locate_envelope_matches_schema(react_app: Path) -> None:
    payload = query_codebase(react_app, "where is checkout?")

    assert_valid(payload)
    assert payload["intent"] == "locate"
    assert payload["answer"]["kind"] == "locate"
    assert payload["answer"]["result_count"] == len(payload["results"])
    assert payload["results"], "the fixture has a /checkout route"
    assert all(row["score"] is not None for row in payload["results"])
    assert payload["filters"]["kinds"]
    assert payload["filters"]["min_relevance"]["route"]["lexical"] > 0


def test_truncated_envelope_matches_schema(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    graph = _graph(
        tmp_path,
        [_route("/"), _route("/a"), _route("/b"), _route("/c"), _route("/t")],
        [
            _edge("/", "/a"),
            _edge("/", "/b"),
            _edge("/", "/c"),
            _edge("/a", "/t"),
            _edge("/b", "/t"),
            _edge("/c", "/t"),
        ],
    )

    payload = _run(monkeypatch, tmp_path, [graph], "/t", max_paths_total=2)

    assert_valid(payload)
    assert payload["answer"]["truncated"] is True
    assert payload["results"][0]["data"]["paths_available"] == 2


def test_project_root_is_relative_posix(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    graph = _graph(
        tmp_path,
        [_route("/"), _route("/checkout")],
        [_edge("/", "/checkout")],
        framework="tanstack-router",
        subdir="apps/web",
    )

    payload = _run(monkeypatch, tmp_path, [graph], "/checkout")

    assert payload["projects"][0]["root"] == "apps/web"
    assert payload["results"][0]["project_root"] == "apps/web"
    assert payload["results"][0]["id"] == "route:apps/web:/checkout"
    assert_valid(payload)


def test_envelope_is_byte_identical_across_runs(react_app: Path) -> None:
    first = json.dumps(query_funnel(react_app, "/checkout"), ensure_ascii=False)
    second = json.dumps(query_funnel(react_app, "/checkout"), ensure_ascii=False)

    assert first == second


def test_schema_rejects_unknown_top_level_key(react_app: Path) -> None:
    payload = query_funnel(react_app, "/checkout")
    tampered = copy.deepcopy(payload)
    tampered["surprise"] = True

    assert not VALIDATOR.is_valid(tampered)


def test_schema_rejects_unbounded_evidence_method(react_app: Path) -> None:
    payload = query_funnel(react_app, "/checkout")
    tampered = copy.deepcopy(payload)
    tampered["results"][0]["evidence"][0]["method"] = "vibes"

    assert not VALIDATOR.is_valid(tampered)


def test_text_render_shows_paths_edges_and_footer(react_app: Path) -> None:
    payload = query_funnel(react_app, "/checkout")
    text = render(payload)

    assert text.startswith("Query: (none)")
    assert "Intent: funnel   Target: /checkout   Scope: all_entries" in text
    assert "Project: . (react-router)" in text
    # Longest-first ordering: the /signin entry produces the longest path.
    assert "1. /signin → / → /cart → /checkout   confidence=high" in text
    assert "2. / → /cart → /checkout   confidence=high" in text
    assert "edge / → /cart" in text and "src/pages/Home.tsx:3" in text
    assert "target /checkout   src/App.tsx:16" in text
    assert text.endswith("Use --format json for the full envelope.")


def test_text_render_reports_unproven_absence(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    graph = _graph(
        tmp_path,
        [_route("/"), _route("/a"), _route("/b"), _route("/c")],
        [_edge("/", "/a"), _edge("/", "/b"), _edge("/", "/c")],
    )

    payload = _run(monkeypatch, tmp_path, [graph], "/c", max_paths_per_entry=1)
    text = render(payload)

    assert "No funnel paths (enumeration_truncated)" in text
    assert "widen --max-paths or --max-depth" in text


def test_text_render_reports_unavailable_intent(react_app: Path) -> None:
    payload = query_codebase(react_app, "what breaks if I change Checkout?")
    text = render(payload)

    assert "Intent: impact" in text
    assert "Unavailable: requires code_graph (introduced in Wave 5)." in text
    assert "intent 'impact' is not available" not in text


def test_text_render_reports_locate(react_app: Path) -> None:
    payload = query_codebase(react_app, "where is checkout?")
    text = render(payload)

    assert "Intent: locate" in text
    assert "route /checkout" in text
    assert text.endswith("Use --format json for the full envelope.")


def test_results_and_projects_are_sorted(react_app: Path) -> None:
    payload = query_funnel(react_app, "/checkout")

    assert [row["root"] for row in payload["projects"]] == sorted(
        row["root"] for row in payload["projects"]
    )
    keys = [
        (row["kind"], row["project_root"], row["title"], row["id"])
        for row in payload["results"]
    ]
    assert keys == sorted(keys)


def test_capabilities_report_every_known_capability(react_app: Path) -> None:
    payload = query_funnel(react_app, "/checkout")
    rows = {row["id"]: row for row in payload["capabilities"]}

    assert rows["journey_graph"]["status"] == "used"
    assert rows["journey_graph"]["required"] is True
    # Wave 3 ships retrieval, so an exact target reports it as skipped, never
    # "unavailable", regardless of which extras are installed.
    assert rows["semantic_search"]["status"] == "skipped"
    assert rows["semantic_search"]["reason"] == "no retrieval for an exact target"
    for capability in ("code_graph", "runtime_validation"):
        assert rows[capability]["status"] == "unavailable"
        assert rows[capability]["required"] is False
    # Event graph exists in Wave 2 but a route target does not use it.
    assert rows["event_graph"]["status"] == "skipped"
    assert rows["event_graph"]["required"] is False
