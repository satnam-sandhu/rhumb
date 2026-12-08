#!/usr/bin/env python3
"""Aggregate ``agent_bench.py`` JSONL into the table the README quotes.

Usage:
    uv run python bench/token_economics/summarize.py /tmp/agent-bench.jsonl
    uv run python bench/token_economics/summarize.py /tmp/agent-bench.jsonl --markdown

Reports the median run per (task, arm), because a single run is noise. Correctness
is the share of runs whose answer matched the task's ground truth. "Total tokens"
is every prompt token the provider billed (input + cache reads/writes) plus output,
so the cost column is just that number times the dated per-Mtok price. The
aggregate table also reports tokens per *correct* answer, so an arm that fails and
retries does not look cheap.
"""

from __future__ import annotations

import argparse
import json
import statistics
from collections import defaultdict
from pathlib import Path

ARM_ORDER = ("grep", "graphify", "rhumb")


def median(values: list[float], digits: int = 1) -> float:
    return round(statistics.median(values), digits) if values else 0.0


def load(path: Path) -> list[dict]:
    records = []
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if line:
                records.append(json.loads(line))
    return records


def aggregate(records: list[dict]) -> dict[tuple[str, str], dict]:
    groups: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for record in records:
        groups[(record["task"], record["arm"])].append(record)

    def processed(run: dict) -> int:
        usage = run["usage"]
        return (
            usage["input_tokens"]
            + usage.get("cache_read_input_tokens", 0)
            + usage.get("cache_creation_input_tokens", 0)
            + usage["output_tokens"]
        )

    summary = {}
    for key, runs in groups.items():
        summary[key] = {
            "runs": len(runs),
            "correct": sum(1 for run in runs if run["score"]["correct"]) / len(runs),
            "input": median([run["usage"]["input_tokens"] for run in runs]),
            "output": median([run["usage"]["output_tokens"] for run in runs]),
            "cache_read": median([run["usage"].get("cache_read_input_tokens", 0) for run in runs]),
            "cost": median([run["cost_usd"] or 0 for run in runs], digits=4),
            "turns": median([run["turns"] for run in runs]),
            "seconds": median([run["duration_s"] for run in runs]),
            # Raw sums, not medians: this is what the invoice and the
            # "cost of a correct answer" number are made of.
            "raw_total": sum(processed(run) for run in runs),
            "raw_cost": sum(run["cost_usd"] or 0 for run in runs),
            "raw_correct": sum(1 for run in runs if run["score"]["correct"]),
        }
        summary[key]["total"] = (
            summary[key]["input"] + summary[key]["cache_read"] + summary[key]["output"]
        )
    return summary


def markdown(summary: dict[tuple[str, str], dict], records: list[dict]) -> str:
    tasks = list(dict.fromkeys(record["task"] for record in records))
    model = next((record.get("model") for record in records if record.get("model")), "")
    runs_per_cell = max(1, len(records) // max(1, len(tasks) * len(ARM_ORDER)))
    lines = [
        f"Model: `{model or 'unknown'}` · {runs_per_cell} runs per cell · "
        "total = input + cache-read + cache-write + output tokens",
        "",
        "| Task | Arm | Correct | Prompt tok | Output tok | Total tok | Cost | Turns |",
        "|---|---|---:|---:|---:|---:|---:|---:|",
    ]
    for task in tasks:
        for arm in ARM_ORDER:
            row = summary.get((task, arm))
            if not row:
                continue
            lines.append(
                f"| {task} | {arm} | {row['correct']:.0%} | {row['input'] + row['cache_read']:,.0f} | "
                f"{row['output']:,.0f} | {row['total']:,.0f} | ${row['cost']:.4f} | {row['turns']:.0f} |"
            )

    lines.append("")
    lines.append("| Per task | Rhumb vs grep | Rhumb vs graphify |")
    lines.append("|---|---:|---:|")
    for task in tasks:
        rhumb = summary.get((task, "rhumb"))
        grep = summary.get((task, "grep"))
        graph = summary.get((task, "graphify"))
        if not rhumb or not rhumb["total"]:
            continue
        vs_grep = f"{grep['total'] / rhumb['total']:.1f}×" if grep else "—"
        vs_graph = f"{graph['total'] / rhumb['total']:.1f}×" if graph else "—"
        lines.append(f"| {task} | {vs_grep} | {vs_graph} |")

    lines.append("")
    lines.append("**All tasks** (sum of per-task medians; tokens-per-correct-answer uses raw totals):")
    lines.append("")
    lines.append("| Arm | Total tok | Total cost | Tokens per correct answer |")
    lines.append("|---|---:|---:|---:|")
    totals: dict[str, dict] = {}
    for arm in ARM_ORDER:
        rows = [summary[(task, arm)] for task in tasks if (task, arm) in summary]
        if not rows:
            continue
        total = sum(row["total"] for row in rows)
        cost = sum(row["cost"] for row in rows)
        raw_total = sum(row["raw_total"] for row in rows)
        raw_correct = sum(row["raw_correct"] for row in rows)
        totals[arm] = {"total": total, "cost": cost, "per_correct": raw_total / max(1, raw_correct)}
        lines.append(
            f"| {arm} | {total:,.0f} | ${cost:.4f} | {totals[arm]['per_correct']:,.0f} |"
        )
    if "grep" in totals and "rhumb" in totals and totals["grep"]["total"]:
        saving = 1 - totals["rhumb"]["total"] / totals["grep"]["total"]
        cost_saving = 1 - totals["rhumb"]["cost"] / totals["grep"]["cost"] if totals["grep"]["cost"] else 0
        lines.append(
            f"| **Rhumb vs grep** | **{saving:.0%} fewer** | **{cost_saving:.0%} cheaper** | "
            f"**{1 - totals['rhumb']['per_correct'] / totals['grep']['per_correct']:.0%} fewer** |"
        )
    if "graphify" in totals and "rhumb" in totals and totals["graphify"]["total"]:
        saving = 1 - totals["rhumb"]["total"] / totals["graphify"]["total"]
        cost_saving = (
            1 - totals["rhumb"]["cost"] / totals["graphify"]["cost"] if totals["graphify"]["cost"] else 0
        )
        lines.append(
            f"| **Rhumb vs graphify** | **{saving:.0%} fewer** | **{cost_saving:.0%} cheaper** | "
            f"**{1 - totals['rhumb']['per_correct'] / totals['graphify']['per_correct']:.0%} fewer** |"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("jsonl", type=Path)
    parser.add_argument("--markdown", action="store_true", help="emit the README table")
    args = parser.parse_args(argv)

    records = load(args.jsonl)
    summary = aggregate(records)
    if args.markdown:
        print(markdown(summary, records))
    else:
        print(json.dumps(
            {f"{task}/{arm}": row for (task, arm), row in summary.items()},
            indent=2,
        ))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
