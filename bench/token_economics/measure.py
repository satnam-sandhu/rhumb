#!/usr/bin/env python3
"""Deterministic discovery-cost measurement for the instrumentation task.

The question this answers: an agent has to place an analytics capture for a
known activation moment. How many bytes must it pull through its context to find
the right code, under three tools?

    grep     – literal keyword search over the repo, then read the hits
    rhumb    – `rhumb <repo> --query ... --kind file --format text`
    graphify – `graphify query ... --graph graph.json --budget N`

No model, no network: this phase is reproducible and CI-friendly. Byte counts
are exact; token counts are an estimate at ``bytes_per_token`` (default 4) and
are always labelled as such. The model-in-the-loop check lives in
``agent_bench.py`` and is what turns these proxies into a cost claim.

Usage
-----
    uv run python bench/token_economics/measure.py \
        --task-set bench/token_economics/tasks.json \
        --repo helix-dashboard=/path/to/helix/dashboard \
        --graphify-graph /path/to/helix/graphify-out/graph.json \
        --out /tmp/token-economics.json

Repos and the graph file are passed in, never assumed, because the benchmark
data is a private production app. To reproduce on public source, pass the
TanStack kitchen-sink checkout instead:

    uv run python bench/token_economics/measure.py \
        --repo helix-dashboard=/path/to/kitchen-sink-file-based

(Add tasks for it to the task set; the questions and ground truth are per repo.)
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

SOURCE_EXTENSIONS = {".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs", ".vue", ".svelte"}
SKIP_DIRS = {
    "node_modules",
    "dist",
    "build",
    "coverage",
    ".git",
    ".next",
    ".svelte-kit",
    ".expo",
    "__pycache__",
}
NOISE_MARKERS = (".test.", ".spec.", "__fixtures__", "__mocks__", ".stories.")


@dataclass
class Arm:
    """One measurement for one tool."""

    name: str
    output_bytes: int = 0
    files: list[str] = field(default_factory=list)
    target_rank: int | None = None
    target_present: bool = False
    duration_s: float = 0.0
    detail: str = ""

    @property
    def tokens(self) -> int:
        return estimate_tokens(self.output_bytes)

    def as_dict(self) -> dict:
        return {
            "output_bytes": self.output_bytes,
            "est_tokens": self.tokens,
            "files": self.files,
            "target_rank": self.target_rank,
            "target_present": self.target_present,
            "duration_s": round(self.duration_s, 2),
            "detail": self.detail,
        }


def estimate_tokens(nbytes: int, per_token: int = 4) -> int:
    return int(round(nbytes / per_token))


def is_source(path: Path) -> bool:
    return path.suffix in SOURCE_EXTENSIONS


def is_noise(rel: Path) -> bool:
    name = rel.name
    if any(marker in name for marker in NOISE_MARKERS):
        return True
    return any(part in {"__fixtures__", "__mocks__"} for part in rel.parts)


def iter_source_files(repo: Path):
    for path in repo.rglob("*"):
        if not path.is_file() or not is_source(path):
            continue
        rel = path.relative_to(repo)
        if any(part in SKIP_DIRS for part in rel.parts):
            continue
        if is_noise(rel):
            continue
        yield path, rel


def grep_arm(repo: Path, terms: list[str], ground_truth: list[str]) -> Arm:
    """What a keyword search surfaces, and how big it is once read.

    This is intentionally generous to the baseline: it counts the whole file for
    every hit, excludes test/fixture noise, and assumes the agent reads every hit
    exactly once. A real agent also reads neighbours and retries, so this is a
    lower bound on the no-tool cost.
    """
    started = time.perf_counter()
    lowered = [term.lower() for term in terms]
    hits: list[tuple[int, int, Path]] = []
    for path, rel in iter_source_files(repo):
        try:
            text = path.read_text(encoding="utf-8", errors="ignore").lower()
        except OSError:
            continue
        occurrences = sum(text.count(term) for term in lowered)
        if occurrences:
            hits.append((occurrences, path.stat().st_size, rel))

    hits.sort(key=lambda item: (-item[0], str(item[2])))
    files = [str(rel) for _, _, rel in hits]
    targets = set(ground_truth)
    rank = next((index + 1 for index, rel in enumerate(files) if rel in targets), None)
    return Arm(
        name="grep",
        output_bytes=sum(size for _, size, _ in hits),
        files=files,
        target_rank=rank,
        target_present=rank is not None,
        duration_s=time.perf_counter() - started,
        detail=f"{len(files)} files match {terms}",
    )


def run(cmd: list[str], cwd: Path | None = None, timeout: int = 180) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd,
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def resolve_rhumb() -> list[str]:
    exe = shutil.which("rhumb")
    if exe:
        return [exe]
    return ["uv", "run", "rhumb"]


def rhumb_arm(repo: Path, question: str, ground_truth: list[str], command: list[str]) -> Arm:
    started = time.perf_counter()
    proc = run(command + [str(repo), "--query", question, "--kind", "file", "--format", "text"])
    duration = time.perf_counter() - started
    out = proc.stdout
    if proc.returncode != 0 and not out:
        return Arm("rhumb", duration_s=duration, detail=f"exit {proc.returncode}: {proc.stderr.strip()[:200]}")

    files = re.findall(r"^\s*\d+\.\s+file\s+(\S+)", out, flags=re.MULTILINE)
    targets = set(ground_truth)
    rank = next((index + 1 for index, rel in enumerate(files) if rel in targets), None)
    return Arm(
        name="rhumb",
        output_bytes=len(out.encode("utf-8")),
        files=files,
        target_rank=rank,
        target_present=rank is not None,
        duration_s=duration,
        detail=f"{len(files)} results",
    )


def graphify_arm(
    question: str, graph: Path, budget: int, ground_truth: list[str], command: list[str]
) -> Arm:
    started = time.perf_counter()
    proc = run(
        command + ["query", question, "--graph", str(graph), "--budget", str(budget)],
    )
    duration = time.perf_counter() - started
    out = (proc.stdout or "") + (proc.stderr or "")
    files = re.findall(r"\[src=([^\s\]]+)", out)
    targets = set(ground_truth)
    rank = next((index + 1 for index, rel in enumerate(files) if rel in targets), None)
    truncated = "TRUNCATED" in out
    return Arm(
        name="graphify",
        output_bytes=len(out.encode("utf-8")),
        files=list(dict.fromkeys(files)),
        target_rank=rank,
        target_present=rank is not None,
        duration_s=duration,
        detail=("truncated at budget" if truncated else "complete") + f", budget={budget}",
    )


def score(task: dict, arms: dict[str, Arm]) -> dict:
    expect = task.get("expect", "hit")
    rhumb = arms["rhumb"]
    if expect == "abstain":
        # Empty results on a successful run is a correct abstain; a failed run
        # is not. ``rhumb_arm`` prefixes failures with "exit".
        correct = not rhumb.files and not rhumb.detail.startswith("exit")
        return {"expected": "abstain", "rhumb_correct": bool(correct)}
    return {
        "expected": "hit",
        "rhumb_correct": rhumb.target_rank == 1,
        "rhumb_in_top_k": rhumb.target_present,
        "grep_contains": arms["grep"].target_present,
        "graphify_contains": arms["graphify"].target_present,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--task-set", type=Path, required=True)
    parser.add_argument("--repo", action="append", default=[], metavar="NAME=PATH")
    parser.add_argument("--graphify-graph", type=Path, default=None)
    parser.add_argument("--graphify-budget", type=int, default=2000)
    parser.add_argument("--rhumb-cmd", default=None, help="override the rhumb executable")
    parser.add_argument("--graphify-cmd", default=None, help="override the graphify executable")
    parser.add_argument("--bytes-per-token", type=int, default=None)
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args(argv)

    spec = json.loads(args.task_set.read_text(encoding="utf-8"))
    per_token = args.bytes_per_token or spec.get("bytes_per_token", 4)
    repos = {}
    for item in args.repo:
        name, _, path = item.partition("=")
        repos[name] = Path(path).expanduser().resolve()
    rhumb_cmd = [args.rhumb_cmd] if args.rhumb_cmd else resolve_rhumb()
    graphify_cmd = [args.graphify_cmd] if args.graphify_cmd else [shutil.which("graphify") or "graphify"]

    results = []
    for task in spec["tasks"]:
        repo = repos.get(task["repo"])
        if repo is None or not repo.is_dir():
            print(f"skip {task['id']}: repo {task['repo']!r} not supplied", file=sys.stderr)
            continue
        ground_truth = task.get("ground_truth", [])
        arms = {"grep": grep_arm(repo, task["grep_terms"], ground_truth)}
        arms["rhumb"] = rhumb_arm(repo, task["question"], ground_truth, rhumb_cmd)
        if args.graphify_graph and args.graphify_graph.is_file():
            arms["graphify"] = graphify_arm(
                task["question"],
                args.graphify_graph,
                args.graphify_budget,
                ground_truth,
                graphify_cmd,
            )
        results.append(
            {
                "id": task["id"],
                "repo": task["repo"],
                "question": task["question"],
                "ground_truth": ground_truth,
                "arms": {name: arm.as_dict() | {"est_tokens": estimate_tokens(arm.output_bytes, per_token)} for name, arm in arms.items()},
                "score": score(task, arms),
            }
        )
        row = results[-1]
        print(
            f"{task['id']:<22} "
            f"grep={row['arms']['grep']['est_tokens']:>7,} tok  "
            f"rhumb={row['arms']['rhumb']['est_tokens']:>5,} tok  "
            f"graphify={row['arms'].get('graphify', {}).get('est_tokens', 0):>5,} tok  "
            f"rhumb_rank={row['arms']['rhumb']['target_rank']}",
            file=sys.stderr,
        )

    payload = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "bytes_per_token": per_token,
        "graphify_budget": args.graphify_budget,
        "results": results,
    }
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        print(f"wrote {args.out}", file=sys.stderr)
    else:
        print(json.dumps(payload, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
