"""Human renderer for the query envelope.

``--format text`` is a view over the same envelope: no second data model, no
re-derivation, no extra facts. Every number printed here already exists in the
JSON.
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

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
            if capability.get("status") == "unavailable"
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

    if answer.get("kind") == "locate":
        return _render_locate(payload, lines, capabilities, unresolved)

    lines.append(
        "Intent: {intent}   Target: {target}   Scope: {scope}".format(
            intent=payload.get("intent"),
            target=answer["subject"].get("route") or answer["subject"].get("name") or "?",
            scope=filters.get("scope"),
        )
    )

    blocks = {block["root"]: block for block in payload.get("projects") or []}

    for result in payload.get("results") or []:
        if result["kind"] == "event":
            lines.extend(_render_event(result, blocks, unresolved, filters))
            continue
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

        lines.extend(_path_lines(paths))

        if data["depth_limited"]:
            lines.append(
                f"   note: search hit max_depth={filters.get('max_depth')}; "
                "longer paths may exist"
            )

    lines.append("")
    lines.append(FOOTER)
    return "\n".join(lines)


def _render_locate(
    payload: Mapping[str, Any],
    lines: list[str],
    capabilities: Sequence[Mapping[str, Any]],
    unresolved: Sequence[Mapping[str, Any]],
) -> str:
    answer = payload["answer"]
    lines.append(
        "Intent: locate   kinds={kinds}   results={count}   per_kind={per_kind}".format(
            kinds=",".join(answer.get("query_kinds") or []),
            count=answer.get("result_count", 0),
            per_kind="yes" if answer.get("per_kind") else "no",
        )
    )
    for capability in capabilities:
        if capability.get("status") == "unavailable" and capability.get("required"):
            lines.append(
                f"Unavailable: requires {capability['id']} ({capability['reason']})."
            )
    for index, result in enumerate(payload.get("results") or [], start=1):
        data = result["data"]
        source = data.get("source_file") or data.get("path") or ""
        line = data.get("source_line") or 1
        lines.append(
            "{index}. {kind} {title}   score={score} relevance={relevance}".format(
                index=index,
                kind=result["kind"],
                title=result["title"],
                score=result["score"],
                relevance=result["relevance"],
            )
        )
        lines.append(
            "   {root} ({framework})   {source}:{line}".format(
                root=result["project_root"],
                framework=result["framework"],
                source=source,
                line=line,
            )
        )
        if result["kind"] == "route":
            paths = (data.get("funnels") or {}).get(data.get("route"), [])
            lines.append(
                "   paths={returned}/{available}   truncated={truncated}".format(
                    returned=len(paths),
                    available=data.get("paths_available", 0),
                    truncated="yes" if data.get("truncated") else "no",
                )
            )
            if paths:
                lines.extend(_path_lines(paths, indent="      "))
        elif result["kind"] == "event":
            lines.append(
                "   linked={links}   paths={count}/{available}".format(
                    links=",".join(data.get("linked_routes") or []) or "-",
                    count=sum(len(paths) for paths in (data.get("funnels") or {}).values()),
                    available=data.get("paths_available", 0),
                )
            )
        elif result["kind"] == "file":
            if data.get("symbols"):
                lines.append("   symbols: " + ", ".join(data["symbols"]))
        elif result["kind"] == "gap":
            lines.append("   " + data["message"])

    if not payload.get("results"):
        for row in unresolved:
            if row.get("kind") in {"no_results", "no_results_incomplete"}:
                lines.append(f"{_label(row)}: {row['message']}")
                break
    lines.append("")
    lines.append(FOOTER)
    return "\n".join(lines)


def _render_event(
    result: Mapping[str, Any],
    blocks: Mapping[str, Mapping[str, Any]],
    unresolved: list[Mapping[str, Any]],
    filters: Mapping[str, Any],
) -> list[str]:
    data = result["data"]
    root = result["project_root"]
    block = blocks.get(root, {})
    total_paths = sum(len(paths) for paths in data["funnels"].values())
    lines = [
        "",
        "Project: {root} ({framework})   event={name}   capture={file}:{line}   "
        "paths={returned}/{available}   truncated={truncated}".format(
            root=root,
            framework=result["framework"],
            name=data["name"],
            file=data["source_file"],
            line=data["source_line"],
            returned=total_paths,
            available=data["paths_available"],
            truncated="yes" if data["truncated"] else "no",
        ),
    ]
    lines.append(
        "   {callee}   detector={detector}   sites={sites}".format(
            callee=data["callee"],
            detector=data["call_sites"][0]["detector"],
            sites=len(data["call_sites"]),
        )
    )
    for link in data["links"]:
        lines.append(
            "   linked {route}   ({method}, {confidence})".format(
                route=link["route"],
                method=link["method"],
                confidence=link["confidence"],
            )
        )

    if not total_paths:
        message = _event_absence_line(root, result, unresolved)
        if message:
            lines.append(message)
        return lines

    for route, paths in data["funnels"].items():
        lines.append(f"   funnels for {route}")
        lines.extend(_path_lines(paths, indent="      "))
    if data["depth_limited"]:
        lines.append(
            f"   note: search hit max_depth={filters.get('max_depth')}; "
            "longer paths may exist"
        )
    return lines


def _path_lines(
    paths: Sequence[Mapping[str, Any]],
    *,
    indent: str = "",
) -> list[str]:
    lines: list[str] = []
    for index, path in enumerate(paths, start=1):
        lines.append(
            "{indent}{index}. {steps}   confidence={confidence}".format(
                indent=indent,
                index=index,
                steps=" → ".join(path["steps"]),
                confidence=path["confidence"],
            )
        )
        for edge in path["edges"]:
            suffix = "   [shared chrome]" if edge.get("shared_chrome") else ""
            for evidence in edge["evidence"] or [
                {"source_file": "?", "source_line": 0, "kind": "?", "confidence": "low"}
            ]:
                lines.append(
                    "{indent}   edge {src} → {dst}  {file}:{line}  ({kind}, {confidence}){suffix}".format(
                        indent=indent,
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
            "{indent}   entry {entry}   {entry_file}:{entry_line}   "
            "target {target}   {target_file}:{target_line}".format(
                indent=indent,
                entry=entry["route"],
                entry_file=entry["source_file"],
                entry_line=entry["source_line"],
                target=target["route"],
                target_file=target["source_file"],
                target_line=target["source_line"],
            )
        )

    return lines


def _event_absence_line(
    root: str,
    result: Mapping[str, Any],
    unresolved: list[Mapping[str, Any]],
) -> str:
    for row in unresolved:
        if row.get("project_root") == root and row.get("kind") == "event_unlinked":
            return "No funnel paths (event_unlinked). " + row["message"]
    for row in unresolved:
        if row.get("project_root") == root and row.get("kind") in ABSENCE_KINDS:
            return f"No funnel paths ({row['kind']}). {row['message']}"
    return "No funnel paths."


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
    if kind == "no_results":
        return "No results"
    if kind == "no_results_incomplete":
        return "No results (incomplete search)"
    if kind == "semantic_search_limited":
        return "Lexical only"
    if kind == "kind_hint_unmet":
        return "Kind hint unmet"
    return "Incomplete" if kind.endswith("_truncated") else "Unresolved"
