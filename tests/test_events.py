"""Event extraction: detectors, the name ladder, coverage, and custom callees."""

from __future__ import annotations

from pathlib import Path

from rhumb.analysis import run_prerequisites
from rhumb.events import DYNAMIC_NAME, extract_events


def _app(tmp: Path, files: dict[str, str]) -> Path:
    app = tmp / "app"
    (app / "src").mkdir(parents=True, exist_ok=True)
    (app / "package.json").write_text(
        '{"name":"shop","dependencies":{"react-router":"7.1.5","react":"18.3.1",'
        '"posthog-js":"1.200.0","@segment/analytics-next":"1.72.0","firebase":"10.13.0"}}\n',
        encoding="utf-8",
    )
    for rel, text in files.items():
        path = app / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return app


def _scan(app: Path, **kwargs):
    return extract_events(run_prerequisites(app), **kwargs)


def _names(app: Path) -> list[str]:
    return [record.name for index in _scan(app).indexes for record in index.records]


def test_posthog_default_named_and_namespace_imports(tmp_path: Path) -> None:
    app = _app(
        tmp_path,
        {
            "src/a.ts": (
                'import posthog from "posthog-js";\n'
                'posthog.capture("default_form");\n'
            ),
            "src/b.ts": (
                'import { capture } from "posthog-js";\n'
                'capture("named_form");\n'
            ),
            "src/c.ts": (
                'import { capture as ph } from "posthog-js";\n'
                'ph("aliased_form");\n'
            ),
            "src/d.ts": (
                'import * as ph from "posthog-js";\n'
                'ph.capture("namespace_form");\n'
            ),
        },
    )

    assert _names(app) == ["aliased_form", "default_form", "named_form", "namespace_form"]


def test_segment_and_firebase_shapes(tmp_path: Path) -> None:
    app = _app(
        tmp_path,
        {
            "src/segment.ts": (
                'import { track } from "@segment/analytics-next";\n'
                'track("segment_event");\n'
            ),
            "src/firebase.ts": (
                'import { logEvent } from "firebase/analytics";\n'
                'logEvent("short_form", {});\n'
                'logEvent(analytics, "long_form", {});\n'
            ),
        },
    )

    assert _names(app) == ["long_form", "segment_event", "short_form"]


def test_a_detector_needs_its_module_imported(tmp_path: Path) -> None:
    app = _app(
        tmp_path,
        {
            "src/local.ts": (
                "function track(name: string) { return name; }\n"
                'track("not_an_event");\n'
            )
        },
    )

    assert _names(app) == []
    assert _scan(app).indexes[0].coverage.complete


def test_name_ladder_rungs(tmp_path: Path) -> None:
    app = _app(
        tmp_path,
        {
            "src/lib/constants.ts": (
                'export const IMPORTED = "imported_const";\n'
                'export const EVENTS = { PROPERTY: "object_property" };\n'
            ),
            "src/lib/barrel.ts": 'export { EVENTS } from "./constants";\n',
            "src/page.ts": (
                'import posthog from "posthog-js";\n'
                'import { IMPORTED, EVENTS } from "./lib/constants";\n'
                "const LOCAL = \"local_const\";\n"
                "const OBJ = { KEY: \"local_object_property\" };\n"
                "posthog.capture(\"literal\");\n"
                "posthog.capture(`template`);\n"
                "posthog.capture(LOCAL);\n"
                "posthog.capture(OBJ.KEY);\n"
                "posthog.capture(IMPORTED);\n"
                "posthog.capture(EVENTS.PROPERTY);\n"
            ),
            "src/barrel_user.ts": (
                'import posthog from "posthog-js";\n'
                'import { EVENTS as E } from "./lib/barrel";\n'
                "posthog.capture(E.PROPERTY);\n"
            ),
        },
    )

    assert _names(app) == [
        "imported_const",
        "literal",
        "local_const",
        "local_object_property",
        "object_property",
        "object_property",
        "template",
    ]


def test_object_argument_form(tmp_path: Path) -> None:
    app = _app(
        tmp_path,
        {
            "src/page.ts": (
                'import posthog from "posthog-js";\n'
                'posthog.capture({ event: "object_event" });\n'
                'posthog.capture({ name: "object_name" });\n'
            )
        },
    )

    assert _names(app) == ["object_event", "object_name"]


def test_barrel_cycle_and_depth_limit_stay_unresolved(tmp_path: Path) -> None:
    app = _app(
        tmp_path,
        {
            "src/a.ts": 'export { NAME } from "./b";\n',
            "src/b.ts": 'export { NAME } from "./a";\n',
            "src/page.ts": (
                'import posthog from "posthog-js";\n'
                'import { NAME } from "./a";\n'
                "posthog.capture(NAME);\n"
            ),
        },
    )

    scan = _scan(app)
    assert scan.indexes[0].records == ()
    assert [item.reason for item in scan.indexes[0].unresolved] == [DYNAMIC_NAME]


def test_dynamic_names_are_unresolved_never_results(tmp_path: Path) -> None:
    app = _app(
        tmp_path,
        {
            "src/page.tsx": (
                'import posthog from "posthog-js";\n'
                "export function Page({ name }: { name: string }) {\n"
                "  posthog.capture(name);\n"
                "  return <div />;\n"
                "}\n"
            )
        },
    )

    scan = _scan(app)
    index = scan.indexes[0]
    assert index.records == ()
    assert len(index.unresolved) == 1
    assert index.unresolved[0].reason == DYNAMIC_NAME
    assert not index.coverage.complete
    assert not scan.complete


def test_custom_event_call(tmp_path: Path) -> None:
    app = _app(
        tmp_path,
        {
            "src/page.ts": (
                "function trackEvent(name: string) { return name; }\n"
                'trackEvent("custom_event");\n'
                "analytics.track('custom_dotted');\n"
            )
        },
    )

    scan = _scan(app, event_calls=("trackEvent", "analytics.track"))
    records = scan.indexes[0].records
    assert [record.name for record in records] == ["custom_dotted", "custom_event"]
    assert {record.detector for record in records} == {"custom"}
    assert not _scan(app).indexes[0].records


def test_dedupe_keeps_call_sites_and_detects_duplicates(tmp_path: Path) -> None:
    app = _app(
        tmp_path,
        {
            "src/a.ts": (
                'import posthog from "posthog-js";\n'
                'posthog.capture("same");\n'
                'posthog.capture("same");\n'
            ),
            "src/b.ts": (
                'import posthog from "posthog-js";\n'
                'posthog.capture("same");\n'
            ),
        },
    )

    records = _scan(app).indexes[0].records
    assert [(record.name, record.source_file, record.source_line) for record in records] == [
        ("same", "src/a.ts", 2),
        ("same", "src/a.ts", 3),
        ("same", "src/b.ts", 2),
    ]


def test_coverage_counts_unsupported_oversize_and_unparsable(tmp_path: Path) -> None:
    app = _app(
        tmp_path,
        {
            "src/component.vue": "<template><div /></template>\n",
            "src/big.ts": 'import posthog from "posthog-js";\n'
            + "\n".join(f'posthog.capture("e{i}");' for i in range(200)),
        },
    )
    (app / "src" / "broken.ts").write_bytes(b'import posthog from "posthog-js";\n\xff\xfe\x00\n')

    scan = _scan(app, max_file_bytes=200)
    coverage = scan.indexes[0].coverage
    assert coverage.skipped_unsupported == 1
    assert coverage.skipped_over_size == 1
    assert coverage.parse_failures == 1
    assert not scan.complete


def test_json_and_extensionless_files_are_not_events(tmp_path: Path) -> None:
    app = _app(
        tmp_path,
        {
            "src/data.json": '{"posthog": {"capture": "nope"}}\n',
            "src/notes.txt": "nope\n",
        },
    )

    scan = _scan(app)
    # .json is excluded from the corpus-wide event scan; .txt is not a corpus
    # file at all (CODE_EXTENSIONS), so neither contributes an event or a skip.
    assert scan.indexes[0].records == ()
    assert scan.indexes[0].coverage.skipped_unsupported == 0
    assert scan.indexes[0].coverage.files_scanned == 0


def test_mjs_cjs_and_jsx_are_scanned(tmp_path: Path) -> None:
    app = _app(
        tmp_path,
        {
            "src/a.mjs": 'import posthog from "posthog-js";\nposthog.capture("mjs_event");\n',
            "src/b.cjs": 'import posthog from "posthog-js";\nposthog.capture("cjs_event");\n',
            "src/c.jsx": (
                'import posthog from "posthog-js";\n'
                'export const C = () => { posthog.capture("jsx_event"); return <div />; };\n'
            ),
        },
    )

    assert _names(app) == ["cjs_event", "jsx_event", "mjs_event"]
