"""Human renderer for the query envelope.

``--format text`` is a view over the same envelope: no second data model, no
re-derivation, no extra facts. Every number printed here already exists in the
JSON.
"""

from __future__ import annotations

from typing import Any, Mapping

ABSENCE_KINDS = {
    "target_not_found",
    "no_inbound_edges",
    "entries_truncated",
    "enumeration_truncated",
    "no_path_within_max_depth",
    "no_path_in_graph",
    "ambiguous_target",
    "missing_edge_evidence",
}

FOOTER = "Use --format json for the full envelope."


def render(payload: Mapping[str, Any]) -> str:
    """Render an envelope as stable, line-oriented text."""
    filters = payload.get("filters") or {}
    capabilities = payload.get("capabilities") or []
    unresolved = payload.get("unresolved") or []
    answer = payload.get("answer")

    lines = [f"Query: {payload.get('query') or '(none)'}"]

    if answer is None:
        lines.append(f"Intent: {payload.get('intent')}")
        failing = [
            capability
            for capability in capabilities
            if capability.get("required") and capability.get("status") != "used"
        ]
        if failing:
            capability = failing[0]
            lines.append(
                f"Unavailable: requires {capability['id']} ({capability['reason']})."
            )
        shown = [
            row
            for row in unresolved
            if not (failing and row.get("kind") == "capability")
        ]
        for row in shown:
            lines.append(f"{_label(row)}: {row['message']}")
        lines.append(FOOTER)
        return "\n".join(lines)

    lines.append(
        "Intent: {intent}   Target: {target}   Scope: {scope}".format(
            intent=payload.get("intent"),
            target=answer["subject"]["route"],
            scope=filters.get("scope"),
        )
    )

    blocks = {block["root"]: block for block in payload.get("projects") or []}

    for result in payload.get("results") or []:
        data = result["data"]
        root = result["project_root"]
        block = blocks.get(root, {})
        paths = data["funnels"].get(data["route"], [])
        lines.append("")
        lines.append(
            "Project: {root} ({framework})   entries={considered}/{total}   "
            "paths={returned}/{available}   truncated={truncated}".format(
                root=root,
                framework=result["framework"],
                considered=block.get("entries_considered", 0),
                total=block.get("total_entries", 0),
                returned=len(paths),
                available=data["paths_available"],
                truncated="yes" if data["truncated"] else "no",
            )
        )

        if not paths:
            lines.append(_absence_line(root, result, unresolved, filters))
            continue

        for index, path in enumerate(paths, start=1):
            lines.append(
                "{index}. {steps}   confidence={confidence}".format(
                    index=index,
                    steps=" → ".join(path["steps"]),
                    confidence=path["confidence"],
                )
            )
            for edge in path["edges"]:
                suffix = "   [shared chrome]" if edge.get("shared_chrome") else ""
                for evidence in edge["evidence"] or [{"source_file": "?", "source_line": 0, "kind": "?", "confidence": "low"}]:
                    lines.append(
                        "   edge {src} → {dst}  {file}:{line}  ({kind}, {confidence}){suffix}".format(
                            src=edge["from"],
                            dst=edge["to"],
                            file=evidence["source_file"],
                            line=evidence["source_line"],
                            kind=evidence["kind"],
                            confidence=evidence["confidence"],
                            suffix=suffix,
                        )
                    )
            entry = path["entry"]
            target = path["target"]
            lines.append(
                "   entry {entry}   {entry_file}:{entry_line}   "
                "target {target}   {target_file}:{target_line}".format(
                    entry=entry["route"],
                    entry_file=entry["source_file"],
                    entry_line=entry["source_line"],
                    target=target["route"],
                    target_file=target["source_file"],
                    target_line=target["source_line"],
                )
            )

        if data["depth_limited"]:
            lines.append(
                f"   note: search hit max_depth={filters.get('max_depth')}; "
                "longer paths may exist"
            )

    lines.append("")
    lines.append(FOOTER)
    return "\n".join(lines)


def _absence_line(
    root: str,
    result: Mapping[str, Any],
    unresolved: list[Mapping[str, Any]],
    filters: Mapping[str, Any],
) -> str:
    for row in unresolved:
        if row.get("project_root") == root and row.get("kind") in ABSENCE_KINDS:
            reason = row["kind"]
            prefix = f"No funnel paths ({reason})."
            if reason == "entries_truncated":
                return (
                    f"No funnel paths (entries_truncated). "
                    f"Raise --max-entries (currently {filters.get('max_entries')})."
                )
            if reason == "enumeration_truncated":
                return (
                    "No funnel paths (enumeration_truncated). Paths may exist; "
                    "widen --max-paths or --max-depth, or narrow the route graph."
                )
            if reason == "no_path_within_max_depth":
                return (
                    "No funnel paths within "
                    f"max_depth={filters.get('max_depth')}."
                )
            if reason == "no_path_in_graph":
                return (
                    f"{prefix} No inbound journey path reaches "
                    f"{result['data']['route']} in the extracted graph."
                )
            return f"{prefix} {row['message']}"
    return "No funnel paths."


def _label(row: Mapping[str, Any]) -> str:
    kind = row.get("kind") or "unresolved"
    if kind == "target_not_found":
        return "Not found"
    if kind == "capability":
        return "Unavailable"
    if kind == "framework_not_registered":
        return "Not analysed"
    if kind == "ambiguous_target":
        return "Ambiguous"
    return "Incomplete" if kind.endswith("_truncated") else "Unresolved"
