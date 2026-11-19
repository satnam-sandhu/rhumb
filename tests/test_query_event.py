"""Event funnels end to end: envelope contract, merge rules, absence, CLI."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from rhumb.cli import main
from rhumb.query import query_codebase, query_funnel
from rhumb.query.render import render
from tests.app_fixtures import write_events_app, write_events_monorepo, write_react_app
from tests.test_query_envelope import assert_valid


def _clean_app(tmp: Path) -> Path:
    """React Router app with one literal capture and no dynamic names."""
    app = write_react_app(tmp)
    (app / "src" / "pages" / "Cart.tsx").write_text(
        'import posthog from "posthog-js";\n'
        'import { Link } from "react-router";\n'
        "export default function Cart() {\n"
        '  posthog.capture("cart_viewed");\n'
        '  return (<div><Link to="/">Home</Link><Link to="/checkout">Checkout</Link></div>);\n'
        "}\n",
        encoding="utf-8",
    )
    return app


def test_event_envelope_validates_and_has_an_event_subject(tmp_path: Path) -> None:
    app = write_events_app(tmp_path)
    payload = query_funnel(app, event="payment_completed")

    assert_valid(payload)
    assert payload["intent"] == "funnel"
    assert payload["counts"] == {"event": 1}
    assert payload["answer"]["subject"] == {
        "kind": "event",
        "name": "payment_completed",
        "project_root": ".",
        "linked_routes": ["/checkout"],
    }
    result = payload["results"][0]
    assert result["kind"] == "event"
    assert result["id"] == "event:.:payment_completed"
    assert result["score"] is None and result["relevance"] is None
    assert result["data"]["links"] == [
        {"route": "/checkout", "method": "page_file", "confidence": "high"}
    ]
    methods = {row["method"]: row for row in result["evidence"]}
    assert "event_capture:posthog" in methods
    assert "event_link:page_file" in methods
    # The link is proven by file equality (high); the *name* came through a
    # barrel, so its capture evidence is inferred (medium).
    assert methods["event_capture:posthog"]["confidence"] == "medium"
    assert all(
        row["analyzer"] in {"journey_graph", "event_graph"} for row in result["evidence"]
    )

    capabilities = {row["id"]: row for row in payload["capabilities"]}
    assert capabilities["event_graph"]["status"] == "used"
    assert capabilities["event_graph"]["required"] is True
    assert capabilities["journey_graph"]["required"] is True


def test_event_funnel_matches_the_same_route_funnel(tmp_path: Path) -> None:
    app = write_events_app(tmp_path)
    event_payload = query_funnel(app, event="payment_completed")
    route_payload = query_funnel(app, "/checkout")

    assert event_payload["results"][0]["data"]["funnels"]["/checkout"] == (
        route_payload["results"][0]["data"]["funnels"]["/checkout"]
    )


def test_layout_event_merges_every_linked_route(tmp_path: Path) -> None:
    app = write_events_app(tmp_path)
    payload = query_funnel(app, event="layout_viewed")
    assert_valid(payload)

    data = payload["results"][0]["data"]
    assert data["linked_routes"] == ["/", "/cart", "/checkout", "/orders"]
    assert set(data["funnels"]) == {"/", "/cart", "/checkout", "/orders"}
    assert payload["answer"]["path_count"] == sum(
        len(paths) for paths in data["funnels"].values()
    )
    assert payload["answer"]["paths_available"] == data["paths_available"]


def test_unlinked_event_is_not_an_absence_claim_about_paths(tmp_path: Path) -> None:
    app = write_events_app(tmp_path)
    payload = query_funnel(app, event="app_started")
    assert_valid(payload)

    assert payload["answer"]["subject"]["linked_routes"] == []
    assert payload["answer"]["path_count"] == 0
    assert payload["results"][0]["data"]["links"] == []
    kinds = {row["kind"] for row in payload["unresolved"]}
    assert "event_unlinked" in kinds
    assert not kinds & {"no_path_in_graph", "no_path_within_max_depth", "no_inbound_edges"}
    unlinked = next(row for row in payload["unresolved"] if row["kind"] == "event_unlinked")
    assert "not computed" in unlinked["message"]
    assert unlinked["source_file"] == "src/lib/analytics.ts"


def test_event_not_found_is_definitive_only_when_coverage_is_complete(
    tmp_path: Path,
) -> None:
    clean = _clean_app(tmp_path / "clean")
    payload = query_funnel(clean, event="never_captured")
    assert_valid(payload)
    assert [row["kind"] for row in payload["unresolved"]] == ["event_not_found"]

    dirty = write_events_app(tmp_path / "dirty")  # contains a dynamic capture
    payload = query_funnel(dirty, event="never_captured")
    assert_valid(payload)
    kinds = [row["kind"] for row in payload["unresolved"]]
    assert "event_not_found_incomplete" in kinds
    assert "event_scan_incomplete" in kinds


def test_ambiguous_case_variants_return_candidates(tmp_path: Path) -> None:
    app = _clean_app(tmp_path)
    (app / "src" / "pages" / "Cart.tsx").write_text(
        'import posthog from "posthog-js";\n'
        "export default function Cart() {\n"
        '  posthog.capture("cart_viewed");\n'
        '  posthog.capture("Cart_Viewed");\n'
        "  return <div />;\n"
        "}\n",
        encoding="utf-8",
    )

    payload = query_funnel(app, event="CART_VIEWED")
    assert_valid(payload)

    assert payload["results"] == []
    row = next(item for item in payload["unresolved"] if item["kind"] == "ambiguous_target")
    assert row["candidates"] == ["Cart_Viewed", "cart_viewed"]


def test_no_inbound_route_still_reports_a_route_absence_reason(tmp_path: Path) -> None:
    app = _clean_app(tmp_path)
    (app / "src" / "pages" / "SignIn.tsx").write_text(
        'import posthog from "posthog-js";\n'
        "export default function SignIn() {\n"
        '  posthog.capture("dead_end_viewed");\n'
        "  return <div />;\n"
        "}\n",
        encoding="utf-8",
    )

    payload = query_funnel(app, event="dead_end_viewed")
    assert_valid(payload)
    row = next(item for item in payload["unresolved"] if item["kind"] == "no_inbound_edges")
    assert "(route /signin)" in row["message"]


def test_same_event_name_in_two_projects_yields_one_result_each(tmp_path: Path) -> None:
    app = write_events_monorepo(tmp_path)
    (app / "packages" / "ui" / "src" / "Button.tsx").write_text(
        'import posthog from "posthog-js";\n'
        "export function Button() {\n"
        '  posthog.capture("web_started");\n'
        "  return <button />;\n"
        "}\n",
        encoding="utf-8",
    )

    payload = query_codebase(app, "what leads to web_started")
    assert_valid(payload)
    assert [row["project_root"] for row in payload["results"]] == ["apps/web", "packages/ui"]


def test_route_token_wins_over_an_event_name_in_free_text(tmp_path: Path) -> None:
    app = write_events_app(tmp_path)
    payload = query_codebase(app, "what leads to /checkout and payment_completed")

    assert_valid(payload)
    assert payload["results"][0]["kind"] == "route"
    assert payload["answer"]["subject"]["kind"] == "route"


def test_event_calls_are_recorded_and_normalized(tmp_path: Path) -> None:
    app = _clean_app(tmp_path)
    (app / "src" / "pages" / "Cart.tsx").write_text(
        "function trackEvent(name: string) { return name; }\n"
        'trackEvent("custom_event");\n'
        "export default function Cart() { return <div />; }\n",
        encoding="utf-8",
    )

    payload = query_funnel(app, event="custom_event", event_calls=("trackEvent", "trackEvent"))
    assert_valid(payload)
    assert payload["filters"]["event_calls"] == ["trackEvent"]
    assert payload["results"][0]["data"]["call_sites"][0]["detector"] == "custom"

    route_payload = query_funnel(app, "/cart")
    assert "event_calls" not in route_payload["filters"]


def test_two_runs_are_byte_identical(tmp_path: Path) -> None:
    app = write_events_app(tmp_path)
    first = json.dumps(query_funnel(app, event="layout_viewed"), sort_keys=True)
    second = json.dumps(query_funnel(app, event="layout_viewed"), sort_keys=True)
    assert first == second


def test_text_render_for_an_event(tmp_path: Path) -> None:
    app = write_events_app(tmp_path)
    text = render(query_funnel(app, event="payment_completed"))

    assert "Target: payment_completed" in text
    assert "event=payment_completed" in text
    assert "linked /checkout" in text
    assert "funnels for /checkout" in text
    assert "Use --format json for the full envelope." in text


def test_cli_event_flag_and_conflicts(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    app = write_events_app(tmp_path)

    assert main([str(app), "--event", "payment_completed"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["answer"]["subject"]["name"] == "payment_completed"

    assert main([str(app), "--event", "payment_completed", "-v"]) == 0
    captured = capsys.readouterr()
    assert "event payment_completed" in captured.err
    assert json.loads(captured.out)["mode"] == "query"

    assert main([str(app), "--event", "payment_completed", "--target", "/checkout"]) == 1
    assert "not both" in capsys.readouterr().err

    assert main([str(app), "--event-call", "trackEvent"]) == 1
    assert "--event-call needs" in capsys.readouterr().err


def test_query_funnel_requires_exactly_one_target(tmp_path: Path) -> None:
    app = write_events_app(tmp_path)

    with pytest.raises(ValueError, match="exactly one of route= or event="):
        query_funnel(app)
    with pytest.raises(ValueError, match="exactly one of route= or event="):
        query_funnel(app, "/checkout", event="payment_completed")


def test_cli_fail_on_empty_for_an_unlinked_event(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    app = write_events_app(tmp_path)
    assert main([str(app), "--event", "app_started", "--fail-on-empty"]) == 3
    payload = json.loads(capsys.readouterr().out)
    assert payload["results"][0]["kind"] == "event"