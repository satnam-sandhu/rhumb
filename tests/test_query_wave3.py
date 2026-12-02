"""Wave 3: documents, lexical index, cache, resolution, locate, retrieval funnels."""

from __future__ import annotations

import json
from importlib import resources
from pathlib import Path

import jsonschema
import pytest

from rhumb.events import extract_events
from rhumb.query import cache as cache_mod
from rhumb.query import corpus as corpus_mod
from rhumb.query import documents as docs_mod
from rhumb.query import envelope as env
from rhumb.query import locate as locate_mod
from rhumb.query import resolution
from rhumb.query.documents import DOCUMENT_KINDS, Document
from rhumb.query.index import (
    DEFAULT_MIN_RELEVANCE,
    LEXICAL_MIN_RELEVANCE,
    HybridIndex,
    effective_min_relevance,
)
from rhumb.query.model import EncoderInfo
from rhumb.query.text import normalize_tokens
from tests.app_fixtures import (
    write_events_app,
    write_events_monorepo,
    write_react_app,
)


def _schema() -> dict:
    return json.loads(
        resources.files("rhumb.query")
        .joinpath("schema", "query-envelope.v1.json")
        .read_text(encoding="utf-8")
    )


def _bucket(token: str) -> int:
    import hashlib

    return int(hashlib.md5(token.encode("utf-8")).hexdigest(), 16) % 32


def assert_valid(payload: dict) -> None:
    validator = jsonschema.Draft202012Validator(_schema())
    errors = sorted(validator.iter_errors(payload), key=lambda error: list(error.path))
    assert not errors, "\n".join(
        f"{list(error.path)}: {error.message}" for error in errors
    )


class FakeEncoder:
    """Deterministic concept encoder: 'paying' and 'payment' share a bucket.

    Unknown words are ignored so a document's incidental tokens cannot drown the
    concept. This is a test double for the vector half, not a language model.
    """

    _CONCEPTS = {"paying": "payment", "pay": "payment"}
    _KEEP = {"payment", "checkout", "cart", "signin", "orders", "analytics", "home"}

    def encode(self, texts):
        vectors = []
        for text in texts:
            vector = [0.0] * 32
            for token in normalize_tokens(text):
                canonical = self._CONCEPTS.get(token, token)
                if canonical in self._KEEP:
                    vector[_bucket(canonical)] += 1.0
            norm = sum(value * value for value in vector) ** 0.5 or 1.0
            vectors.append([value / norm for value in vector])
        return vectors


@pytest.fixture()
def fake_model(monkeypatch: pytest.MonkeyPatch) -> FakeEncoder:
    encoder = FakeEncoder()
    monkeypatch.setattr(locate_mod, "model2vec_installed", lambda: True)
    monkeypatch.setattr(
        locate_mod,
        "load_encoder",
        lambda *args, **kwargs: (encoder, EncoderInfo("fake", "test")),
    )
    return encoder


@pytest.fixture()
def cache_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "cache"
    monkeypatch.setattr(cache_mod, "cache_root", lambda: root)
    return root


# --- documents -------------------------------------------------------------


def test_documents_cover_every_kind_without_source_text(tmp_path: Path) -> None:
    app = write_react_app(tmp_path)
    built = docs_mod.build_documents(
        corpus_mod.build(app, need_events=True), kinds=None, caps=object()
    )

    kinds = {document.kind for document in built.documents}
    assert {"framework", "route", "file", "gap"} <= kinds
    route = next(
        document for document in built.documents if document.doc_id == "route:.:/checkout"
    )
    assert route.title == "/checkout"
    assert route.method == "route_definition"
    assert "export default function" not in route.text

    file_doc = next(
        document
        for document in built.documents
        if document.doc_id == "file:.:src/pages/Checkout.tsx"
    )
    assert "Checkout" in file_doc.payload["symbols"]
    assert "react-router" not in file_doc.text


def test_build_outputs_are_never_indexed_as_project_files(tmp_path: Path) -> None:
    """Generated bundles must not become locate results or cache churn.

    `SKIP_DIRS` drives the source walk, and every corpus file becomes a `file`
    document, so an unlisted build directory would add thousands of fake hits.
    """
    app = write_react_app(tmp_path)
    noise = [
        "node_modules/pkg",
        "dist/assets",
        "build/static",
        "out/static",
        ".next/static/chunks",
        ".svelte-kit/output",
        ".expo/web",
        ".turbo/cache",
        ".yarn/releases",
        "coverage/lcov-report",
        "venv/lib",
    ]
    for directory in noise:
        generated = app / directory
        generated.mkdir(parents=True, exist_ok=True)
        (generated / "bundle.js").write_text("export const noise = 1;", encoding="utf-8")

    built = docs_mod.build_documents(
        corpus_mod.build(app, need_events=True), kinds=None, caps=object()
    )
    indexed = {
        document.payload.get("path")
        for document in built.documents
        if document.kind == "file"
    }

    assert "src/pages/Checkout.tsx" in indexed
    assert not any(
        (path or "").startswith(tuple(directory.split("/")[0] for directory in noise))
        for path in indexed
    )


def test_documents_assign_monorepo_files_to_the_deepest_project(tmp_path: Path) -> None:
    app = write_events_monorepo(tmp_path)
    corpus = corpus_mod.build(app, need_events=True)
    built = docs_mod.build_documents(corpus, kinds=None, caps=object())

    roots = {document.project_root for document in built.documents}
    assert {"apps/web", "packages/ui"} <= roots
    web_files = {
        document.payload["path"]
        for document in built.documents
        if document.kind == "file" and document.project_root == "apps/web"
    }
    ui_files = {
        document.payload["path"]
        for document in built.documents
        if document.kind == "file" and document.project_root == "packages/ui"
    }
    assert web_files and ui_files
    assert "src/pages/Home.tsx" in web_files
    assert "src/Button.tsx" in ui_files
    # Relative paths repeat across packages; the project root disambiguates them.
    assert "src/App.tsx" in web_files and "src/App.tsx" in ui_files
    ids = [document.doc_id for document in built.documents]
    assert len(ids) == len(set(ids))


def test_event_documents_are_one_per_project_name(tmp_path: Path) -> None:
    app = write_events_app(tmp_path)
    corpus = corpus_mod.build(app, need_events=True)
    built = docs_mod.build_documents(corpus, kinds=None, caps=object())

    events = [document for document in built.documents if document.kind == "event"]
    assert len({document.doc_id for document in events}) == len(events)
    payment = next(document for document in events if document.title == "payment_completed")
    assert payment.payload["linked_routes"] == ["/checkout"]
    assert payment.method.startswith("event_capture:")


# --- index -----------------------------------------------------------------


def _doc(kind: str, title: str, text: str, root: str = ".") -> Document:
    return Document(
        doc_id=f"{kind}:{root}:{title}",
        kind=kind,
        title=title,
        text=text,
        project_root=root,
        source_file=f"src/{title}",
        source_line=1,
        payload={},
    )


def test_lexical_index_tolerates_a_typo_and_orders_by_relevance() -> None:
    index = HybridIndex(
        [
            _doc("route", "/checkout", "/checkout Checkout src/pages/Checkout.tsx"),
            _doc("route", "/cart", "/cart Cart src/pages/Cart.tsx"),
            _doc("file", "src/pages/Checkout.tsx", "src/pages/Checkout.tsx Checkout"),
        ]
    )

    hits = index.search("chekout")

    assert hits[0].document.title == "/checkout"
    assert hits[0].lexical >= LEXICAL_MIN_RELEVANCE["route"]
    assert all(hit.score <= 1.0 for hit in hits)


def test_index_gate_rejects_unrelated_text_and_never_forces_a_hit() -> None:
    index = HybridIndex([_doc("route", "/checkout", "checkout cart payment")])

    assert index.search("quantum flux capacitor") == []
    assert index.search("checkout", min_relevance=1.01) == []


def test_index_scores_match_payload_and_per_kind_limit() -> None:
    index = HybridIndex(
        [
            _doc("route", "/checkout", "checkout"),
            _doc("file", "src/pages/Checkout.tsx", "checkout"),
            _doc("event", "checkout_started", "checkout"),
        ]
    )

    hits = index.search("checkout", per_kind=True, top_k=1)

    assert {hit.document.kind for hit in hits} == {"route", "file", "event"}
    assert all(hit.match_payload()["rrf"] > 0 for hit in hits)


def test_effective_min_relevance_reports_both_measures() -> None:
    payload = effective_min_relevance(
        ["route", "event"], override=None, vector_available=True
    )

    assert payload["route"]["vector"] == DEFAULT_MIN_RELEVANCE["route"]
    assert payload["route"]["lexical"] == LEXICAL_MIN_RELEVANCE["route"]
    assert effective_min_relevance(
        ["route"], override=0.2, vector_available=True
    ) == 0.2


# --- cache -----------------------------------------------------------------


def test_cache_roundtrip_and_no_query_text(tmp_path: Path, cache_dir: Path) -> None:
    document = _doc("route", "/checkout", "checkout payment")
    payload = {
        "schema": cache_mod.CACHE_SCHEMA,
        "builder_version": cache_mod.BUILDER_VERSION,
        "rhumb_version": __import__("rhumb").__version__,
        "model": None,
        "event_calls": [],
        "settings": "test",
        "project_root": ".",
        "manifest": {"files": {}, "hash": "abc"},
        "documents": [document],
    }

    assert cache_mod.save(project_key="p1", key="k1", payload=payload)
    loaded = cache_mod.load(
        project_key="p1", key="k1", manifest_hash="abc", project_root="."
    )

    assert loaded and loaded["documents"][0].doc_id == document.doc_id
    blob = (cache_dir / "p1" / "k1.json").read_text(encoding="utf-8")
    assert "my secret query" not in blob


def test_cache_rejects_manifest_and_project_mismatch(
    cache_dir: Path,
) -> None:
    payload = {
        "schema": cache_mod.CACHE_SCHEMA,
        "builder_version": cache_mod.BUILDER_VERSION,
        "rhumb_version": __import__("rhumb").__version__,
        "model": None,
        "event_calls": [],
        "settings": "test",
        "project_root": ".",
        "manifest": {"files": {}, "hash": "abc"},
        "documents": [],
    }
    assert cache_mod.save(project_key="p1", key="k1", payload=payload)

    assert cache_mod.load(
        project_key="p1", key="k1", manifest_hash="other", project_root="."
    ) is None
    assert cache_mod.load(
        project_key="p1", key="k1", manifest_hash="abc", project_root="apps/web"
    ) is None


def test_file_manifest_changes_with_content(tmp_path: Path) -> None:
    root = tmp_path / "app"
    path = root / "src" / "App.tsx"
    path.parent.mkdir(parents=True)
    path.write_text("one", encoding="utf-8")
    first = cache_mod.file_manifest([path], root)

    path.write_text("two", encoding="utf-8")
    second = cache_mod.file_manifest([path], root)

    assert first["hash"] != second["hash"]


# --- resolution ------------------------------------------------------------


class _Hit:
    def __init__(self, kind: str, title: str, root: str = ".") -> None:
        self.document = _doc(kind, title, title, root=root)
        self.score = 0.9
        self.relevance = 0.5
        self.rrf = 0.03
        self.lexical_rank = 1
        self.vector_rank = 1


def test_resolution_requires_one_candidate_per_project() -> None:
    one = resolution.resolve_retrieval([_Hit("route", "/checkout")])
    assert one.subjects[0].title == "/checkout"

    two = resolution.resolve_retrieval(
        [_Hit("route", "/checkout"), _Hit("event", "payment_completed")]
    )
    assert not two.subjects
    assert two.ambiguous[0][1] == (
        "event:.:payment_completed",
        "route:.:/checkout",
    )


def test_resolution_honours_a_kind_hint_and_discloses_an_unmet_hint() -> None:
    hinted = resolution.resolve_retrieval(
        [_Hit("route", "/checkout"), _Hit("event", "payment_completed")],
        hint="event",
    )
    assert hinted.subjects[0].kind == "event"

    unmet = resolution.resolve_retrieval([_Hit("route", "/checkout")], hint="event")
    assert not unmet.subjects
    assert unmet.unmet_hint == (".",)


def test_resolution_is_per_project() -> None:
    resolved = resolution.resolve_retrieval(
        [
            _Hit("route", "/checkout", root="apps/web"),
            _Hit("event", "payment_completed", root="packages/ui"),
        ]
    )
    assert {subject.project_root for subject in resolved.subjects} == {
        "apps/web",
        "packages/ui",
    }


# --- locate ----------------------------------------------------------------


def test_locate_returns_gated_results_with_funnels_and_valid_schema(
    tmp_path: Path,
) -> None:
    app = write_react_app(tmp_path)
    payload = locate_mod.query_locate(
        app, "where is checkout?", kinds=["route", "file"], cache=False
    )

    assert_valid(payload)
    assert payload["backend"] in {env.BACKEND_LEXICAL, env.BACKEND_MODEL2VEC}
    assert payload["answer"]["kind"] == "locate"
    assert payload["results"][0]["kind"] in {"route", "file"}
    assert all(result["score"] is not None for result in payload["results"])
    route = next(result for result in payload["results"] if result["kind"] == "route")
    assert route["data"]["funnels"]
    assert route["data"]["match"]["rrf"] > 0
    assert payload["filters"]["min_relevance"]
    assert payload["capabilities"][2]["id"] == "semantic_search"
    assert payload["capabilities"][2]["status"] == "used"


def test_locate_miss_is_explicit_and_never_forced(tmp_path: Path) -> None:
    app = write_react_app(tmp_path)
    payload = locate_mod.query_locate(app, "quantum flux capacitor", cache=False)

    assert_valid(payload)
    assert payload["results"] == []
    kinds = {row["kind"] for row in payload["unresolved"]}
    assert kinds & {"no_results", "no_results_incomplete"}


def test_locate_lexical_only_discloses_the_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(locate_mod, "model2vec_installed", lambda: False)
    app = write_react_app(tmp_path)
    payload = locate_mod.query_locate(app, "checkout")

    semantic = next(
        row for row in payload["capabilities"] if row["id"] == "semantic_search"
    )
    assert semantic["status"] == "used"
    assert semantic["reason"] == "lexical-only: model2vec not installed"
    assert "semantic_search_limited" in {row["kind"] for row in payload["unresolved"]}
    assert payload["model"] is None
    assert payload["backend"] == env.BACKEND_LEXICAL
    assert payload["filters"]["min_relevance"]["route"]["vector"] is None


def test_locate_require_vectors_errors_without_the_extra(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(locate_mod, "model2vec_installed", lambda: False)
    app = write_react_app(tmp_path)

    with pytest.raises(ValueError, match="model2vec is not installed"):
        locate_mod.query_locate(app, "checkout", require_vectors=True)


def test_weights_unavailable_falls_back_to_lexical_with_a_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Missing weights are a provisioning problem, not a broken codebase.

    The default answer stays usable, but the envelope names the downgrade and
    the warning explains how to fix it.
    """
    app = write_react_app(tmp_path)
    monkeypatch.setattr(locate_mod, "model2vec_installed", lambda: True)

    def unavailable(*args: object, **kwargs: object) -> None:
        raise locate_mod.ModelUnavailable("could not load the vector model: no network")

    monkeypatch.setattr(locate_mod, "load_encoder", unavailable)
    diagnostics: dict = {}
    payload = locate_mod.query_locate(app, "checkout", diagnostics=diagnostics)

    semantic = next(
        row for row in payload["capabilities"] if row["id"] == "semantic_search"
    )
    assert semantic["status"] == "used"
    assert semantic["reason"] == "lexical-only: model weights unavailable"
    assert "semantic_search_limited" in {row["kind"] for row in payload["unresolved"]}
    assert payload["backend"] == env.BACKEND_LEXICAL
    assert payload["model"] is None
    assert diagnostics["vector_note"] == "model weights unavailable"
    assert diagnostics["vector_warning"].startswith("could not load")


def test_require_vectors_errors_when_weights_are_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = write_react_app(tmp_path)
    monkeypatch.setattr(locate_mod, "model2vec_installed", lambda: True)

    def unavailable(*args: object, **kwargs: object) -> None:
        raise locate_mod.ModelUnavailable("weights are not cached")

    monkeypatch.setattr(locate_mod, "load_encoder", unavailable)

    with pytest.raises(ValueError, match="weights are not cached"):
        locate_mod.query_locate(app, "checkout", require_vectors=True)


def test_vectors_can_be_disabled_without_loading_the_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = write_react_app(tmp_path)

    def unexpected(*args: object, **kwargs: object) -> None:
        raise AssertionError("--no-vectors must not touch the encoder")

    monkeypatch.setattr(locate_mod, "model2vec_installed", lambda: True)
    monkeypatch.setattr(locate_mod, "load_encoder", unexpected)
    diagnostics: dict = {}
    payload = locate_mod.query_locate(app, "checkout", vectors=False, diagnostics=diagnostics)

    semantic = next(
        row for row in payload["capabilities"] if row["id"] == "semantic_search"
    )
    assert semantic["reason"] == "lexical-only: vectors disabled (--no-vectors)"
    assert payload["backend"] == env.BACKEND_LEXICAL
    assert diagnostics["vector_note"] == "vectors disabled (--no-vectors)"
    assert "vector_warning" not in diagnostics


def test_require_vectors_and_no_vectors_are_mutually_exclusive(tmp_path: Path) -> None:
    app = write_react_app(tmp_path)

    with pytest.raises(ValueError, match="require_vectors"):
        locate_mod.query_locate(app, "checkout", vectors=False, require_vectors=True)


def test_warm_retrieval_provisions_the_encoder_and_one_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cache_dir: Path
) -> None:
    encoder = FakeEncoder()
    app = write_react_app(tmp_path)
    monkeypatch.setattr(locate_mod, "model2vec_installed", lambda: True)
    monkeypatch.setattr(
        locate_mod,
        "load_encoder",
        lambda *args, **kwargs: (encoder, EncoderInfo("fake", "test")),
    )

    payload = locate_mod.warm_retrieval(app)

    assert payload["status"] == "ready"
    assert payload["model"]["name"] == "fake"
    assert payload["vectors"] is True
    assert payload["documents"] and payload["documents"] > 0
    assert payload["projects"] == ["."]



def test_locate_rejects_unknown_kind_and_bad_caps(tmp_path: Path) -> None:
    app = write_react_app(tmp_path)

    with pytest.raises(ValueError, match="unknown result kind"):
        locate_mod.query_locate(app, "checkout", kinds=["widget"])
    with pytest.raises(ValueError, match="top_k"):
        locate_mod.query_locate(app, "checkout", top_k=51)
    with pytest.raises(ValueError, match="needs query text"):
        locate_mod.query_locate(app, "")


def test_locate_evidence_is_non_empty_and_methods_are_known(
    tmp_path: Path,
) -> None:
    app = write_react_app(tmp_path)
    payload = locate_mod.query_locate(
        app, "checkout", kinds=["route", "file", "framework", "gap"], cache=False
    )

    for result in payload["results"]:
        assert result["evidence"], result["kind"]
        for row in result["evidence"]:
            assert row["analyzer"] in {"journey_graph", "event_graph", "document_builder"}
            assert row["method"] in {
                "route_definition",
                "file_document",
                "framework_detection",
                "gap_record",
            } or row["method"].startswith(("event_capture:", "nav_edge:", "event_link:"))


def test_locate_cache_is_deterministic(
    tmp_path: Path, cache_dir: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    app = write_react_app(tmp_path)
    first = locate_mod.query_locate(app, "checkout", kinds=["route", "file"])
    second = locate_mod.query_locate(app, "checkout", kinds=["route", "file"])

    assert json.dumps(first, ensure_ascii=False) == json.dumps(second, ensure_ascii=False)


# --- retrieval-backed funnel ----------------------------------------------


def test_funnel_retrieval_resolves_a_vague_target(
    tmp_path: Path, fake_model: FakeEncoder
) -> None:
    app = write_events_app(tmp_path)
    payload = locate_mod.query_locate(
        app, "where is payment completed?", kinds=["event"], cache=False
    )
    assert payload["results"]
    assert payload["results"][0]["kind"] == "event"

    from rhumb.query import query_codebase

    funnel = query_codebase(app, "my activation event is user paying", cache=False)
    assert funnel["answer"]["kind"] == "funnel"
    assert funnel["answer"]["subject"]["name"] == "payment_completed"
    assert funnel["answer"]["target_resolution"]["method"] == "retrieval"
    assert funnel["backend"] == env.BACKEND_MODEL2VEC
    assert funnel["results"][0]["score"] is not None
    assert funnel["results"][0]["data"]["match"]["rrf"] > 0


def test_funnel_retrieval_ambiguity_lists_every_candidate(
    tmp_path: Path, fake_model: FakeEncoder
) -> None:
    app = write_events_app(tmp_path)

    payload = locate_mod.funnel_miss_envelope(
        run=locate_mod.run_retrieval(
            app, "checkout", kinds=["route", "event"], cache=False
        )[0],
        resolved=resolution.RetrievalResolution(
            subjects=(),
            ambiguous=((".", ("event:.:payment_completed", "route:.:/checkout")),),
            unmet_hint=(),
        ),
        query="checkout",
        scope="all_entries",
        from_route=None,
        caps=locate_mod.Caps(),
        kinds=["route", "event"],
        event_calls=(),
    )

    assert_valid(payload)
    row = next(row for row in payload["unresolved"] if row["kind"] == "ambiguous_target")
    assert row["candidates"] == ["event:.:payment_completed", "route:.:/checkout"]


def test_funnel_retrieval_is_skipped_for_exact_targets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = write_react_app(tmp_path)

    def explode(*args, **kwargs):
        raise AssertionError("exact-target funnel must not load the model")

    monkeypatch.setattr(locate_mod, "load_encoder", explode)
    from rhumb.query import query_funnel

    payload = query_funnel(app, "/checkout")

    semantic = next(
        row for row in payload["capabilities"] if row["id"] == "semantic_search"
    )
    assert semantic["status"] == "skipped"
    assert semantic["reason"] == "no retrieval for an exact target"


def test_route_token_miss_is_terminal_not_retrieved(
    tmp_path: Path, fake_model: FakeEncoder
) -> None:
    from rhumb.query import query_codebase

    app = write_events_app(tmp_path)
    payload = query_codebase(app, "what leads to /chekout?", cache=False)

    assert payload["answer"] is None
    assert {row["kind"] for row in payload["unresolved"]} == {"target_not_found"}
    assert payload["backend"] == env.BACKEND_JOURNEY_GRAPH


def test_extract_symbols_is_top_level_only(tmp_path: Path) -> None:
    from rhumb.journeys.parse_js import extract_symbols, parse_js_ts

    path = tmp_path / "symbols.ts"
    path.write_text(
        "export function visible() { const hidden = 1; return hidden; }\n"
        "export const VALUE = 1;\n"
        "export interface Shape { x: number }\n"
        "export { other as renamed };\n"
        "class Local {}\n",
        encoding="utf-8",
    )
    parsed = parse_js_ts(path)

    symbols = extract_symbols(parsed)

    assert symbols == ("Local", "Shape", "VALUE", "renamed", "visible")


def test_no_results_never_cooccurs_with_target_not_found(tmp_path: Path) -> None:
    from rhumb.query import query_codebase

    app = write_react_app(tmp_path)
    payload = query_codebase(app, "what leads to /nope?", cache=False)
    kinds = {row["kind"] for row in payload["unresolved"]}

    assert "target_not_found" in kinds
    assert not kinds & {"no_results", "no_results_incomplete"}
