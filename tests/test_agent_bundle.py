"""Agent bundle: layout, manifest integrity, chunking, mappings, failures."""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

import pytest

from rhumb.bundle import BundleError, build_agent_bundle
from rhumb.bundle.chunking import chunk_source
from rhumb.cli import main


class FakeEncoder:
    def __init__(self, dim: int = 8) -> None:
        self.dim = dim

    def encode(self, texts):
        vectors = []
        for text in texts:
            digest = hashlib.sha256(text.encode("utf-8")).digest()
            raw = [((digest[i % len(digest)] + i + 1) % 97) + 1 for i in range(self.dim)]
            # intentionally non-unit length so the bundle must normalize it
            vectors.append([value * 2.0 for value in raw])
        return vectors


INFO = {"name": "fake-model", "revision": "test-rev"}


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _make_app(tmp: Path) -> Path:
    app = tmp / "app"
    _write(
        app,
        "package.json",
        '{"name":"shop","dependencies":{"react-router":"7.1.5","react":"18.3.1",'
        '"posthog-js":"1.200.0"}}\n',
    )
    _write(
        app,
        "src/App.tsx",
        """import { BrowserRouter, Route, Routes } from "react-router";
import Home from "./pages/Home";
import Orders from "./pages/Orders";
import OrderDetail from "./pages/OrderDetail";

export default function App() {
  return (
    <BrowserRouter>
      <Routes>
        <Route path="/" element={<Home />} />
        <Route path="/orders" element={<Orders />} />
        <Route path="/orders/:id" element={<OrderDetail />} />
      </Routes>
    </BrowserRouter>
  );
}
""",
    )
    _write(
        app,
        "src/pages/Home.tsx",
        'import { Link } from "react-router";\n'
        "export default function Home() {\n"
        '  return <Link to="/orders">Orders</Link>;\n'
        "}\n",
    )
    _write(
        app,
        "src/pages/Orders.tsx",
        'import { Link, useNavigate } from "react-router";\n'
        "export default function Orders() {\n"
        "  const navigate = useNavigate();\n"
        "  useEffect(() => { navigate('/'); }, []);\n"
        '  return <Link to="/orders/:id">One</Link>;\n'
        "}\n",
    )
    _write(
        app,
        "src/pages/OrderDetail.tsx",
        'import { useEffect } from "react";\n'
        'import posthog from "posthog-js";\n'
        "const FLAG = 'orders_v2';\n"
        "export default function OrderDetail() {\n"
        "  const enabled = posthog.getFeatureFlag(FLAG);\n"
        "  const handleContinue = () => {\n"
        '    posthog.capture("order_completed");\n'
        "  };\n"
        "  useEffect(() => { document.title = 'Order'; }, []);\n"
        "  return <button onClick={handleContinue}>Continue</button>;\n"
        "}\n",
    )
    _write(
        app,
        "src/api/route.ts",
        "export async function GET() { return new Response('ok'); }\n",
    )
    _write(app, "src/env.ts", "export const x = 1;\n")
    _write(app, ".env.local", "SECRET_TOKEN=do-not-read\n")
    _write(app, "src/credentials.ts", "export const secret = 'nope';\n")
    _write(app, "src/bloated.ts", "export const big = '" + "x" * 2000 + "';\n")
    return app


def _read_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _expected_bundle_id(directory: Path) -> str:
    hashes = {}
    for filename in (
        "routes.jsonl",
        "journeys.jsonl",
        "mappings.jsonl",
        "chunks.jsonl",
        "embeddings.jsonl",
    ):
        hashes[filename] = hashlib.sha256((directory / filename).read_bytes()).hexdigest()
    payload = "\n".join(f"{name}\0{hashes[name]}" for name in hashes)
    return "sha256:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()


def test_build_bundle_shape_and_integrity(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    out = tmp_path / "bundle"
    manifest = build_agent_bundle(
        app,
        out,
        encoder=FakeEncoder(),
        encoder_info=INFO,
        max_scan_file_bytes=1000,
        generated_at="2026-12-24T00:00:00Z",
    )

    assert sorted(path.name for path in out.iterdir()) == [
        "chunks.jsonl",
        "embeddings.jsonl",
        "journeys.jsonl",
        "manifest.json",
        "mappings.jsonl",
        "routes.jsonl",
    ]
    assert manifest["schema_version"] == "rhumb.agent.v1"
    assert manifest["complete"] is True
    assert manifest["embedding"]["required"] is True
    assert manifest["embedding"]["model"] == "fake-model"
    assert manifest["embedding"]["dimension"] == 8
    assert manifest["embedding"]["normalized"] is True
    assert manifest["embedding"]["chunker"] == "rhumb.token_window.v1"
    assert manifest["repo"]["root"] == "."
    assert manifest["bundle_id"] == _expected_bundle_id(out)
    assert json.loads((out / "manifest.json").read_text()) == manifest
    assert any("over-size" in warning for warning in manifest["warnings"])

    for filename in (
        "routes.jsonl",
        "journeys.jsonl",
        "mappings.jsonl",
        "chunks.jsonl",
        "embeddings.jsonl",
    ):
        raw = (out / filename).read_bytes()
        assert raw.endswith(b"\n")
        assert manifest["outputs"][filename]["count"] == len(_read_jsonl(out / filename))
        assert manifest["outputs"][filename]["sha256"] == hashlib.sha256(raw).hexdigest()

    routes = _read_jsonl(out / "routes.jsonl")
    assert routes == sorted(routes, key=lambda row: (row["path"], row["project_root"]))
    paths = [row["path"] for row in routes]
    assert all(path.startswith("/") for path in paths)
    detail = next(row for row in routes if row["path"] == "/orders/:id")
    assert detail["dynamic_segments"] == ["id"]
    assert detail["parent_route"] == "/orders"
    assert detail["source_symbol"] == "OrderDetail"
    detail_id = detail["route_id"]

    mappings = _read_jsonl(out / "mappings.jsonl")
    events = [row for row in mappings if row["kind"] == "event_capture"]
    assert len(events) == 1
    event = events[0]
    assert event["event"] == "order_completed"
    assert event["name_norm"] == "order_completed"
    assert event["method"] == "capture"
    assert event["file"] == "src/pages/OrderDetail.tsx"
    assert event["line"] == 7
    assert event["surface"] == "handleContinue"
    assert detail_id in event["route_ids"]

    flags = [row for row in mappings if row["kind"] == "feature_flag"]
    assert any(row["flag"] == "orders_v2" and row["call"] == "getFeatureFlag" for row in flags)
    assert all(row["file"] for row in flags)

    handlers = [row for row in mappings if row["kind"] == "handler_candidate"]
    assert any(
        row["handler_kind"] == "click"
        and row["symbol"] == "handleContinue"
        and row["file"] == "src/pages/OrderDetail.tsx"
        for row in handlers
    )
    assert any(row["handler_kind"] == "effect" for row in handlers)
    assert any(
        row["handler_kind"] == "route_handler" and row["symbol"] == "GET"
        for row in handlers
    )
    assert any(row["handler_kind"] == "navigation" for row in handlers)
    assert all(row["file"].startswith("src/") or row["file"] == "src/api/route.ts" for row in handlers)

    chunks = _read_jsonl(out / "chunks.jsonl")
    assert chunks == sorted(chunks, key=lambda row: (row["file_path"], row["start_line"]))
    chunk_files = {row["file_path"] for row in chunks}
    assert ".env.local" not in chunk_files
    assert "src/credentials.ts" not in chunk_files
    assert "src/bloated.ts" not in chunk_files
    for chunk in chunks:
        source_lines = (app / chunk["file_path"]).read_text().splitlines()
        assert chunk["chunk_text"] == "\n".join(
            source_lines[chunk["start_line"] - 1 : chunk["end_line"]]
        )
        expected_hash = hashlib.sha256(
            f"{chunk['file_path']}:{chunk['start_line']}:{chunk['end_line']}\n"
            f"{chunk['chunk_text']}".encode()
        ).hexdigest()
        assert chunk["content_hash"] == expected_hash
        assert chunk["chunk_id"] == "chunk:" + expected_hash
        assert chunk["reasons"] == sorted(set(chunk["reasons"]))
        assert "coverage" in chunk["reasons"]
    detail_chunk = next(
        row
        for row in chunks
        if row["file_path"] == "src/pages/OrderDetail.tsx"
        and row["start_line"] <= 7 <= row["end_line"]
    )
    assert detail_id in detail_chunk["route_ids"]
    assert "order_completed" in detail_chunk["event_names"]
    assert "event_capture" in detail_chunk["reasons"]
    assert "feature_flag" in detail_chunk["reasons"]
    assert detail_chunk["journey_ids"]

    embeddings = _read_jsonl(out / "embeddings.jsonl")
    assert len(embeddings) == len(chunks)
    for chunk, embedding in zip(chunks, embeddings):
        assert embedding["chunk_id"] == chunk["chunk_id"]
        assert embedding["content_hash"] == chunk["content_hash"]
        assert embedding["embedding_model"] == "fake-model"
        assert embedding["embedding_dim"] == 8
        vector = embedding["embedding"]
        assert len(vector) == 8
        assert all(math.isfinite(value) for value in vector)
        assert abs(math.sqrt(sum(value * value for value in vector)) - 1.0) < 1e-3

    journeys = _read_jsonl(out / "journeys.jsonl")
    assert journeys == sorted(journeys, key=lambda row: (row["end_route"], row["project_root"]))
    for journey in journeys:
        for index, path in enumerate(journey["paths"]):
            assert path["path_id"] == f"{journey['journey_id']}:path:{index}"
            for step_index, step in enumerate(path["steps"]):
                assert step["index"] == step_index
                assert step["route"] == path["routes"][step_index]
                assert step["via"] in {
                    None,
                    "link",
                    "redirect",
                    "router_push",
                    "tab",
                    "form_submit",
                    "unknown",
                }


def test_build_is_deterministic_and_supports_empty_chunks(tmp_path: Path) -> None:
    app = tmp_path / "app"
    _write(app, "package.json", '{"name":"empty","dependencies":{"react-router":"7.0.0","react":"18.0.0"}}\n')
    _write(
        app,
        "src/App.tsx",
        'import { Route, Routes } from "react-router";\n'
        "export default function App() { return <Routes><Route path=\"/\" element={<div/>} /></Routes>; }\n",
    )
    first = tmp_path / "one"
    second = tmp_path / "two"
    manifest_one = build_agent_bundle(
        app,
        first,
        encoder=FakeEncoder(),
        encoder_info=INFO,
        max_files=0,
        generated_at="2026-12-24T00:00:00Z",
    )
    manifest_two = build_agent_bundle(
        app,
        second,
        encoder=FakeEncoder(),
        encoder_info=INFO,
        max_files=0,
        generated_at="2026-12-24T00:00:00Z",
    )
    assert manifest_one == manifest_two
    for filename in ("routes.jsonl", "journeys.jsonl", "mappings.jsonl", "chunks.jsonl", "embeddings.jsonl"):
        assert (first / filename).read_bytes() == (second / filename).read_bytes()
    assert manifest_one["outputs"]["chunks.jsonl"]["count"] == 0
    assert manifest_one["outputs"]["embeddings.jsonl"]["count"] == 0
    assert manifest_one["embedding"]["dimension"] == 8
    assert manifest_one["limits"]["truncated_files"] is True


def test_chunking_is_token_bounded_and_line_aligned() -> None:
    text = "\n".join(f"line {index} " + "word " * 4 for index in range(20))
    chunks = chunk_source(
        text,
        count_tokens=lambda value: len(value.split()),
        max_tokens=20,
        overlap_tokens=7,
    )
    assert chunks
    assert chunks[0].start_line == 1
    assert chunks[-1].end_line == 20
    for chunk in chunks:
        assert len(chunk.chunk_text.split()) <= 20
        lines = chunk.chunk_text.split("\n")
        assert len(lines) == chunk.end_line - chunk.start_line + 1
    assert any(
        chunks[i + 1].start_line <= chunks[i].end_line
        for i in range(len(chunks) - 1)
    )
    assert chunk_source("  \n\n", count_tokens=len) == []
    oversized = chunk_source(
        "one huge line\nsmall",
        count_tokens=lambda value: 1000 if value == "one huge line" else 1,
        context_limit=512,
    )
    assert oversized[0].oversized is True
    assert (oversized[0].start_line, oversized[0].end_line) == (1, 1)
    assert oversized[1].oversized is False
    assert oversized[1].chunk_text == "small"


def test_unresolved_flag_becomes_gap(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    _write(
        app,
        "src/dynamicFlag.ts",
        'import posthog from "posthog-js";\n'
        "export function check(name: string) { return posthog.getFeatureFlag(name); }\n",
    )
    out = tmp_path / "bundle"
    build_agent_bundle(
        app,
        out,
        encoder=FakeEncoder(),
        encoder_info=INFO,
        generated_at="2026-12-24T00:00:00Z",
    )
    gaps = [
        row
        for row in _read_jsonl(out / "mappings.jsonl")
        if row["kind"] == "gap" and "unresolved feature flag" in row["message"]
    ]
    assert gaps
    assert gaps[0]["file"] == "src/dynamicFlag.ts"
    assert gaps[0]["confidence"] == "low"


@pytest.mark.parametrize(
    "encoder",
    [
        type("Raises", (), {"encode": lambda self, texts: (_ for _ in ()).throw(RuntimeError("boom"))})(),
        type("Partial", (), {"encode": lambda self, texts: [[1.0, 0.0]] * max(0, len(texts) - 1)})(),
        type("Zero", (), {"encode": lambda self, texts: [[0.0, 0.0]] * len(texts)})(),
        type("Nan", (), {"encode": lambda self, texts: [[float("nan"), 1.0]] * len(texts)})(),
    ],
)
def test_embedding_failures_abort_and_preserve_previous_output(tmp_path: Path, encoder) -> None:
    app = _make_app(tmp_path)
    out = tmp_path / "bundle"
    out.mkdir()
    sentinel = out / "previous.txt"
    sentinel.write_text("keep me", encoding="utf-8")

    with pytest.raises(BundleError):
        build_agent_bundle(
            app,
            out,
            encoder=encoder,
            encoder_info=INFO,
            generated_at="2026-12-24T00:00:00Z",
        )

    assert sentinel.read_text() == "keep me"
    assert sorted(path.name for path in out.iterdir()) == ["previous.txt"]
    assert not (out / "manifest.json").exists()


def test_cli_bundle_failure_exits_nonzero(tmp_path: Path, monkeypatch, capsys) -> None:
    app = _make_app(tmp_path)
    out = tmp_path / "bundle"

    from rhumb.query.model import ModelUnavailable

    monkeypatch.setattr(
        "rhumb.query.model.load_encoder",
        lambda *args, **kwargs: (_ for _ in ()).throw(ModelUnavailable("no weights")),
    )
    code = main([str(app), "--agent-bundle", str(out)])
    assert code != 0
    assert not out.exists()
    assert "no weights" in capsys.readouterr().err


def test_bundle_mode_conflicts_with_journey(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    with pytest.raises(SystemExit):
        main([str(app), "--agent-bundle", str(tmp_path / "out"), "--journey"])


def test_monorepo_project_scoping(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    for name, path, component in (
        ("web", "/", "Home"),
        ("admin", "/admin", "Admin"),
    ):
        project = repo / "apps" / name
        _write(
            project,
            "package.json",
            '{"name":"%s","dependencies":{"react-router":"7.0.0","react":"18.0.0"}}\n'
            % name,
        )
        _write(
            project,
            "src/App.tsx",
            'import { Route, Routes } from "react-router";\n'
            f'import {component} from "./pages/{component}";\n'
            f'export default function App() {{ return <Routes><Route path="{path}" element={{<{component} />}} /></Routes>; }}\n',
        )
        _write(
            project,
            f"src/pages/{component}.tsx",
            f"export default function {component}() {{ return <div>{name}</div>; }}\n",
        )
    out = tmp_path / "bundle"
    manifest = build_agent_bundle(
        repo,
        out,
        encoder=FakeEncoder(),
        encoder_info=INFO,
        generated_at="2026-12-24T00:00:00Z",
    )
    routes = _read_jsonl(out / "routes.jsonl")
    assert {(row["project_root"], row["path"]) for row in routes} == {
        ("apps/admin", "/admin"),
        ("apps/web", "/"),
    }
    web_route = next(row for row in routes if row["project_root"] == "apps/web")
    assert web_route["route_id"] == "route:apps/web:/"
    assert web_route["source_file"] == "apps/web/src/pages/Home.tsx"
    chunks = _read_jsonl(out / "chunks.jsonl")
    web_chunks = [
        row for row in chunks if row["file_path"] == "apps/web/src/pages/Home.tsx"
    ]
    assert web_chunks
    assert web_route["route_id"] in web_chunks[0]["route_ids"]
    assert manifest["projects"] == [
        {"root": "apps/admin", "framework": "react-router"},
        {"root": "apps/web", "framework": "react-router"},
    ]


def test_unicode_crlf_nonutf8_and_symlink_escape(tmp_path: Path) -> None:
    app = tmp_path / "app"
    _write(
        app,
        "package.json",
        '{"name":"uni","dependencies":{"next":"15.0.0","react":"18.0.0"}}\n',
    )
    app.joinpath("app").mkdir(parents=True, exist_ok=True)
    # CRLF file
    (app / "app/page.tsx").write_bytes(
        b"export default function Page() {\r\n  return <div>hi</div>;\r\n}\r\n"
    )
    _write(
        app,
        "app/caf\u00e9/page.tsx",
        "export default function Cafe() { return <div>caf\u00e9</div>; }\n",
    )
    _write(app, "app/bad.ts", "export const ok = 1;\n")
    (app / "app/bad.ts").write_bytes(b"\xff\xfe\x00broken")
    outside = tmp_path / "outside.ts"
    outside.write_text("export const escaped = 'no';\n", encoding="utf-8")
    (app / "src").mkdir(exist_ok=True)
    (app / "src/escape.ts").symlink_to(outside)

    out = tmp_path / "bundle"
    manifest = build_agent_bundle(
        app,
        out,
        encoder=FakeEncoder(),
        encoder_info=INFO,
        generated_at="2026-12-24T00:00:00Z",
    )
    raw_chunks = (out / "chunks.jsonl").read_bytes()
    assert "caf\u00e9".encode("utf-8") in raw_chunks
    assert b"\\u00e9" not in raw_chunks
    chunks = _read_jsonl(out / "chunks.jsonl")
    files = {row["file_path"] for row in chunks}
    assert "src/escape.ts" not in files
    assert "app/bad.ts" not in files
    assert any("skipped undecodable file: app/bad.ts" in warning for warning in manifest["warnings"])
    page_chunk = next(row for row in chunks if row["file_path"] == "app/page.tsx")
    assert "\r" not in page_chunk["chunk_text"]
    assert page_chunk["chunk_text"].splitlines() == [
        "export default function Page() {",
        "  return <div>hi</div>;",
        "}",
    ]
    routes = _read_jsonl(out / "routes.jsonl")
    cafe_route = next(row for row in routes if "caf\u00e9" in row["path"])
    assert cafe_route["source_file"] == "app/caf\u00e9/page.tsx"


def test_success_replaces_existing_output_and_file_target(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    out = tmp_path / "bundle"
    out.mkdir()
    (out / "stale.txt").write_text("old", encoding="utf-8")
    build_agent_bundle(
        app,
        out,
        encoder=FakeEncoder(),
        encoder_info=INFO,
        generated_at="2026-12-24T00:00:00Z",
    )
    assert not (out / "stale.txt").exists()
    assert (out / "manifest.json").is_file()

    file_target = tmp_path / "also-bundle"
    file_target.write_text("I am a file", encoding="utf-8")
    build_agent_bundle(
        app,
        file_target,
        encoder=FakeEncoder(),
        encoder_info=INFO,
        generated_at="2026-12-24T00:00:00Z",
    )
    assert file_target.is_dir()
    assert (file_target / "manifest.json").is_file()


def test_max_chunks_zero_and_max_files_priority(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    empty = tmp_path / "empty-chunks"
    manifest = build_agent_bundle(
        app,
        empty,
        encoder=FakeEncoder(),
        encoder_info=INFO,
        max_chunks=0,
        generated_at="2026-12-24T00:00:00Z",
    )
    assert manifest["outputs"]["chunks.jsonl"]["count"] == 0
    assert manifest["outputs"]["embeddings.jsonl"]["count"] == 0
    assert manifest["limits"]["truncated_chunks"] is True
    assert manifest["complete"] is True
    assert manifest["embedding"]["dimension"] == 8

    one = tmp_path / "one-file"
    manifest_one = build_agent_bundle(
        app,
        one,
        encoder=FakeEncoder(),
        encoder_info=INFO,
        max_files=1,
        generated_at="2026-12-24T00:00:00Z",
    )
    assert manifest_one["limits"]["truncated_files"] is True
    chunks = _read_jsonl(one / "chunks.jsonl")
    assert {row["file_path"] for row in chunks} == {"src/pages/Home.tsx"}


def test_embedding_batch_dimension_mismatch_aborts(tmp_path: Path) -> None:
    app = tmp_path / "app"
    _write(app, "package.json", '{"name":"bulk","dependencies":{"next":"15.0.0","react":"18.0.0"}}\n')
    lines = "\n".join(f"export const value{index} = {index};" for index in range(70))
    _write(app, "app/page.tsx", lines + "\n")

    class MismatchEncoder:
        def __init__(self) -> None:
            self.calls = 0

        def encode(self, texts):
            self.calls += 1
            if self.calls == 1:
                return FakeEncoder().encode(texts)
            return [[1.0, 0.0] for _ in texts]

    out = tmp_path / "bundle"
    with pytest.raises(BundleError):
        build_agent_bundle(
            app,
            out,
            encoder=MismatchEncoder(),
            encoder_info=INFO,
            chunk_tokens=1,
            overlap_tokens=0,
            generated_at="2026-12-24T00:00:00Z",
        )
    assert not out.exists()


def test_flag_detectors_across_supported_sdks(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    _write(
        app,
        "src/flags/posthog.ts",
        'import posthog from "posthog-js";\nconst NAME = "ph_flag";\n'
        "export const value = posthog.getFeatureFlag(NAME);\n",
    )
    _write(
        app,
        "src/flags/launchdarkly.ts",
        'import { variation } from "launchdarkly-react-client-sdk";\n'
        'export const value = variation("ld_flag", false);\n',
    )
    _write(
        app,
        "src/flags/unleash.ts",
        'import { isEnabled } from "unleash-proxy-client";\n'
        'export const value = isEnabled("unleash_flag");\n',
    )
    _write(
        app,
        "src/flags/statsig.ts",
        'import { checkGate } from "statsig-js";\n'
        'export const value = checkGate("statsig_flag");\n',
    )
    _write(
        app,
        "src/flags/openfeature.ts",
        'import { getBooleanValue } from "@openfeature/web-sdk";\n'
        'export const value = getBooleanValue("of_flag", false);\n',
    )
    out = tmp_path / "bundle"
    build_agent_bundle(
        app,
        out,
        encoder=FakeEncoder(),
        encoder_info=INFO,
        generated_at="2026-12-24T00:00:00Z",
    )
    flags = {
        row["flag"]
        for row in _read_jsonl(out / "mappings.jsonl")
        if row["kind"] == "feature_flag"
    }
    assert {
        "orders_v2",
        "ph_flag",
        "ld_flag",
        "unleash_flag",
        "statsig_flag",
        "of_flag",
    } <= flags


def test_event_name_normalization_and_canonical_jsonl(tmp_path: Path) -> None:
    app = _make_app(tmp_path)
    _write(
        app,
        "src/pages/Orders.tsx",
        'import { Link } from "react-router";\n'
        'import posthog from "posthog-js";\n'
        "export default function Orders() {\n"
        '  posthog.capture("Purchase Completed!");\n'
        '  return <Link to="/orders/:id">One</Link>;\n'
        "}\n",
    )
    out = tmp_path / "bundle"
    build_agent_bundle(
        app,
        out,
        encoder=FakeEncoder(),
        encoder_info=INFO,
        generated_at="2026-12-24T00:00:00Z",
    )
    events = [
        row
        for row in _read_jsonl(out / "mappings.jsonl")
        if row["kind"] == "event_capture" and row["event"] == "Purchase Completed!"
    ]
    assert len(events) == 1
    assert events[0]["name_norm"] == "purchase_completed"
    for filename in (
        "routes.jsonl",
        "journeys.jsonl",
        "mappings.jsonl",
        "chunks.jsonl",
        "embeddings.jsonl",
    ):
        for line in (out / filename).read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            assert line == json.dumps(
                row,
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
            )


def test_zero_routes_bundle_and_cli_stdout_manifest(tmp_path: Path, monkeypatch, capsys) -> None:
    app = tmp_path / "app"
    _write(
        app,
        "package.json",
        '{"name":"noroutes","dependencies":{"react-router":"7.0.0","react":"18.0.0"}}\n',
    )
    _write(app, "src/main.ts", "export const boot = true;\n")
    out = tmp_path / "bundle"

    import rhumb.bundle as bundle_mod

    real_build = bundle_mod.build_agent_bundle

    def injected_build(repo, output, **kwargs):
        return real_build(
            repo,
            output,
            encoder=FakeEncoder(),
            encoder_info=INFO,
            generated_at="2026-12-24T00:00:00Z",
            **kwargs,
        )

    monkeypatch.setattr(bundle_mod, "build_agent_bundle", injected_build)
    code = main([str(app), "--agent-bundle", str(out)])
    assert code == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    assert captured.out == (out / "manifest.json").read_text(encoding="utf-8")
    manifest = json.loads(captured.out)
    assert manifest["complete"] is True
    assert manifest["outputs"]["routes.jsonl"]["count"] == 0
    assert manifest["outputs"]["journeys.jsonl"]["count"] == 0
    assert manifest["outputs"]["chunks.jsonl"]["count"] == 1


def test_duplicate_route_paths_collapse_to_unique_ids(tmp_path: Path) -> None:
    app = tmp_path / "app"
    _write(
        app,
        "package.json",
        '{"name":"dups","dependencies":{"react-router":"7.0.0","react":"18.0.0"}}\n',
    )
    _write(
        app,
        "src/main.tsx",
        'import { createBrowserRouter } from "react-router";\n'
        'const router = createBrowserRouter([\n'
        '  { path: "/", element: <div>a</div> },\n'
        '  { path: "/", element: <div>b</div> },\n'
        "]);\n",
    )
    out = tmp_path / "bundle"
    manifest = build_agent_bundle(
        app,
        out,
        encoder=FakeEncoder(),
        encoder_info=INFO,
        generated_at="2026-12-24T00:00:00Z",
    )
    routes = _read_jsonl(out / "routes.jsonl")
    assert len({row["route_id"] for row in routes}) == len(routes)
    assert [row["path"] for row in routes] == ["/"]
    assert any("duplicate route id collapsed" in warning for warning in manifest["warnings"])
    gaps = [
        row
        for row in _read_jsonl(out / "mappings.jsonl")
        if row["kind"] == "gap" and "duplicate route path collapsed" in row["message"]
    ]
    assert len(gaps) == 1


def test_default_export_component_symbols(tmp_path: Path) -> None:
    app = tmp_path / "app"
    _write(
        app,
        "package.json",
        '{"name":"exports","dependencies":{"next":"15.0.0","react":"18.0.0"}}\n',
    )
    _write(
        app,
        "app/page.tsx",
        "const RedirectPage = async () => null;\n"
        "export default RedirectPage;\n",
    )
    _write(
        app,
        "app/docs/page.tsx",
        "export const generateStaticParams = () => [];\n"
        "export async function generateMetadata() { return {}; }\n"
        "export default async function Page() { return null; }\n",
    )
    out = tmp_path / "bundle"
    build_agent_bundle(
        app,
        out,
        encoder=FakeEncoder(),
        encoder_info=INFO,
        generated_at="2026-12-24T00:00:00Z",
    )
    routes = {row["path"]: row for row in _read_jsonl(out / "routes.jsonl")}
    assert routes["/"]["source_symbol"] == "RedirectPage"
    assert routes["/"]["source_line"] == 1
    assert routes["/docs"]["source_symbol"] == "Page"
    assert routes["/docs"]["source_line"] == 3


def test_no_code_or_no_frontend_fails_without_output(tmp_path: Path, capsys) -> None:
    no_code = tmp_path / "no-code"
    no_code.mkdir()
    out = tmp_path / "out-one"
    assert main([str(no_code), "--agent-bundle", str(out)]) != 0
    assert not out.exists()

    no_frontend = tmp_path / "no-frontend"
    _write(no_frontend, "package.json", '{"name":"plain","dependencies":{}}\n')
    _write(no_frontend, "src/main.ts", "export const x = 1;\n")
    out_two = tmp_path / "out-two"
    assert main([str(no_frontend), "--agent-bundle", str(out_two)]) != 0
    assert not out_two.exists()
    assert "Error:" in capsys.readouterr().err
