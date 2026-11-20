"""Wave 3.5: nav config/anchors/param matching, file guard, cache/LRU."""

from __future__ import annotations

import json
from importlib import resources
from pathlib import Path

import jsonschema
import pytest

from rhumb.analysis import run_prerequisites
from rhumb.events import extract_events
from rhumb.journey import extract_journeys
from rhumb.query import cache as cache_mod
from rhumb.query.documents import Document
from rhumb.query.funnels import query_funnel
from rhumb.query.index import HybridIndex
from rhumb.query.locate import query_locate
from tests.app_fixtures import write_tanstack_nav_app


def _schema() -> dict:
    return json.loads(
        resources.files("rhumb.query")
        .joinpath("schema", "query-envelope.v1.json")
        .read_text(encoding="utf-8")
    )


def _graph(tmp_path: Path):
    app = write_tanstack_nav_app(tmp_path)
    return app, extract_journeys(run_prerequisites(app))[0]


def test_nav_config_extracts_array_elements_and_nested_parents(tmp_path: Path) -> None:
    _, graph = _graph(tmp_path)
    targets = {(edge.kind, edge.to_path) for edge in graph.edges}

    assert ("nav_config", "/agents") in targets
    assert ("nav_config", "/journey") in targets
    # Non-array API objects and external links are not navigation.
    assert ("nav_config", "/admin") not in targets
    assert not any(kind == "nav_config" and "example.com" in target for kind, target in targets)


def test_anchor_extraction_handles_hash_links_and_skips_fragments(tmp_path: Path) -> None:
    _, graph = _graph(tmp_path)
    targets = {(edge.kind, edge.to_path) for edge in graph.edges}

    assert ("anchor", "/terms") in targets
    assert ("anchor", "/pricing") in targets
    assert ("anchor", "#section") not in targets
    assert ("anchor", "/") not in targets  # "#/pricing" must not collapse to root
    assert not any(kind == "anchor" and "example.com" in target for kind, target in targets)


def test_anchor_only_file_is_scanned(tmp_path: Path) -> None:
    _, graph = _graph(tmp_path)
    files = {edge.source_file for edge in graph.edges if edge.kind == "anchor"}

    assert "src/components/footer.tsx" in files
    assert "src/components/param-link.tsx" in files


def test_literal_concrete_path_matches_a_param_route(tmp_path: Path) -> None:
    _, graph = _graph(tmp_path)
    params = {
        edge.to_path
        for edge in graph.edges
        if edge.source_file == "src/components/param-link.tsx"
    }

    assert params == {"/agent/$agentId"}


def test_flat_layout_is_reported(tmp_path: Path) -> None:
    _, graph = _graph(tmp_path)
    layouts = {route.url_path: route.layout for route in graph.routes}

    assert layouts["/agents"] == "src/routes/_shell.tsx"


def test_normalize_nav_literal_never_collapses_hash_links_to_root() -> None:
    from rhumb.journeys.tanstack_router import normalize_nav_literal

    assert normalize_nav_literal("#/pricing") == "/pricing"
    assert normalize_nav_literal("/pricing") == "/pricing"
    assert normalize_nav_literal("#section") is None
    assert normalize_nav_literal("https://example.com") is None


def test_absence_message_names_extraction_gaps(tmp_path: Path) -> None:
    app = write_tanstack_nav_app(tmp_path)
    payload = query_funnel(app, "/orphan", scope="all_entries")

    row = next(row for row in payload["unresolved"] if row["kind"] == "no_inbound_edges")
    assert "extraction gap" in row["message"]
    assert "no extracted inbound navigation edge targets" in row["message"]


def test_anchor_evidence_validates_against_the_schema(tmp_path: Path) -> None:
    app = write_tanstack_nav_app(tmp_path)
    payload = query_funnel(app, "/terms", scope="all_entries")

    methods = {
        row["method"]
        for result in payload["results"]
        for row in result["evidence"]
    }
    assert "nav_edge:anchor" in methods
    jsonschema.validate(payload, _schema())


def _doc(kind: str, title: str, text: str) -> Document:
    return Document(
        doc_id=f"{kind}:.:{title}",
        kind=kind,
        title=title,
        text=text,
        project_root=".",
        source_file=title,
        source_line=1,
        payload={},
    )


def _index() -> HybridIndex:
    return HybridIndex(
        [
            _doc("file", "src/routes/demo.tsx", "src routes demo tsx const export"),
            _doc("file", "src/lib/events.ts", "src lib events ts const export EVENTS"),
            _doc("file", "src/types/market.ts", "src types market ts"),
            _doc("file", "src/pages/Checkout.tsx", "src pages checkout tsx"),
        ]
    )


def test_file_guard_rejects_character_ngram_collisions() -> None:
    index = _index()

    assert index.search("kubernetes deployment", kinds=["file"]) == []
    assert index.search("marketing header", kinds=["file"]) == []


def test_file_guard_keeps_typos_and_morphological_matches() -> None:
    index = _index()

    assert index.search("chekout", kinds=["file"])[0].document.title == "src/pages/Checkout.tsx"
    assert index.search("shared event constants", kinds=["file"])[0].document.title == (
        "src/lib/events.ts"
    )


def test_min_relevance_override_bypasses_the_file_guard() -> None:
    index = _index()

    assert index.search(
        "kubernetes deployment", kinds=["file"], min_relevance=0.0
    )


def test_stat_manifest_does_not_read_file_contents(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "a.ts"
    path.write_text("x", encoding="utf-8")

    def explode(*args, **kwargs):
        raise AssertionError("stat_manifest must not read file contents")

    monkeypatch.setattr(Path, "read_bytes", explode)
    manifest = cache_mod.stat_manifest([path], tmp_path)

    assert manifest["hash"]
    assert manifest["files"]["a.ts"]["size"] == 1


def test_cache_stat_fast_path_and_content_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "cache"
    monkeypatch.setattr(cache_mod, "cache_root", lambda: root)
    payload = {
        "schema": cache_mod.CACHE_SCHEMA,
        "builder_version": cache_mod.BUILDER_VERSION,
        "rhumb_version": __import__("rhumb").__version__,
        "model": None,
        "event_calls": [],
        "settings": "test",
        "project_root": ".",
        "stat_hash": "stat-1",
        "manifest": {"files": {}, "hash": "content-1"},
        "documents": [],
    }
    assert cache_mod.save(project_key="p", key="k", payload=payload)

    assert cache_mod.load(
        project_key="p", key="k", stat_hash="stat-1", project_root="."
    )
    assert cache_mod.load(
        project_key="p", key="k", manifest_hash="content-1", project_root="."
    )
    assert (
        cache_mod.load(
            project_key="p", key="k", stat_hash="other", project_root="."
        )
        is None
    )


def test_stat_cache_can_be_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RHUMB_NO_STAT_CACHE", "1")
    assert cache_mod.stat_cache_enabled() is False
    monkeypatch.delenv("RHUMB_NO_STAT_CACHE")
    assert cache_mod.stat_cache_enabled() is True


def test_event_scan_ignores_prose_mentions_of_a_detector(tmp_path: Path) -> None:
    app = write_tanstack_nav_app(tmp_path)
    (app / "src" / "components" / "copy.tsx").write_text(
        'export const copy = "See /integrations/posthog/connect";\n',
        encoding="utf-8",
    )

    scan = extract_events(run_prerequisites(app))

    assert scan.complete is True
    assert all(index.coverage.parse_failures == 0 for index in scan.indexes)


def test_locate_index_cache_hits_and_invalidates_on_edit(tmp_path: Path) -> None:
    app = write_tanstack_nav_app(tmp_path)
    first: dict = {}
    second: dict = {}
    query_locate(app, "where is agents", diagnostics=first)
    query_locate(app, "where is agents", diagnostics=second)

    assert first["index_cache"] in {"miss", "bypass"}
    assert second["index_cache"] == "hit"

    (app / "src" / "lib" / "constants.ts").write_text(
        "export const NAV = [];\n", encoding="utf-8"
    )
    third: dict = {}
    query_locate(app, "where is agents", diagnostics=third)
    assert third["index_cache"] != "hit"


def test_locate_index_cache_bypasses_when_disabled(tmp_path: Path) -> None:
    app = write_tanstack_nav_app(tmp_path)
    diagnostics: dict = {}
    query_locate(app, "where is agents", cache=False, diagnostics=diagnostics)

    assert diagnostics["index_cache"] == "bypass"
