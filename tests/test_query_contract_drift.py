"""Wave 1 → Wave 2 contract drift: route answers change in exactly three paths.

Wave 2 is not allowed to reshape Wave 1's route output by accident. This test
pins the Wave 1 envelope (captured before the event graph landed) and fails on
any changed JSON path that is not in the allowlist below. Adding a path here is
a deliberate contract decision that must be recorded in
``src/rhumb/query/schema/README.md``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from rhumb.query import query_funnel
from tests.app_fixtures import write_react_app

GOLDEN = Path(__file__).parent / "golden" / "query" / "route_funnel.wave1.json"

#: The only route-query paths Waves 2-3 may change.
ALLOWED_DRIFT = {
    # Wave 2 fills the page file when derivation is provable (schema: nullable).
    "results[0].data.page_file",
    # The event graph exists now, so a route query reports it as skipped instead
    # of claiming the build cannot run it at all.
    "capabilities[1].status",
    "capabilities[1].reason",
    # Wave 3 ships retrieval, so semantic_search is skipped for an exact target
    # in every environment (never "unavailable"; availability is per query).
    "capabilities[2].status",
    "capabilities[2].reason",
}


def _flatten(payload: Any, prefix: str = "") -> dict[str, Any]:
    flat: dict[str, Any] = {}
    if isinstance(payload, dict):
        for key, value in payload.items():
            flat.update(_flatten(value, f"{prefix}.{key}" if prefix else key))
    elif isinstance(payload, list):
        for index, value in enumerate(payload):
            flat.update(_flatten(value, f"{prefix}[{index}]"))
    else:
        flat[prefix] = payload
    return flat


def test_route_envelope_only_changes_the_allowlisted_paths(tmp_path: Path) -> None:
    expected = json.loads(GOLDEN.read_text(encoding="utf-8"))
    actual = query_funnel(write_react_app(tmp_path), "/checkout")
    actual["rhumb_version"] = "<version>"  # a release must not fail this test

    before = _flatten(expected)
    after = _flatten(actual)

    drift = set()
    for path in sorted(set(before) | set(after)):
        if before.get(path, "<missing>") != after.get(path, "<missing>"):
            drift.add(path)

    assert drift <= ALLOWED_DRIFT, (
        "undeclared route-answer drift: "
        + ", ".join(sorted(drift - ALLOWED_DRIFT))
        + " (declare it in schema/README.md and extend ALLOWED_DRIFT, or revert it)"
    )
    # The allowlisted changes must actually happen; a silent revert is drift too.
    assert drift == ALLOWED_DRIFT


def test_wave1_golden_still_validates_against_the_current_schema() -> None:
    """Additive schema changes must keep every old document valid."""
    from importlib import resources

    import jsonschema

    golden = json.loads(GOLDEN.read_text(encoding="utf-8"))
    schema = json.loads(
        resources.files("rhumb.query")
        .joinpath("schema", "query-envelope.v1.json")
        .read_text(encoding="utf-8")
    )
    jsonschema.validate(golden, schema)
