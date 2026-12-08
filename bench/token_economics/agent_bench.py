#!/usr/bin/env python3
"""Model-in-the-loop check for the token-economics claim.

Runs the same instrumentation task through three tool surfaces on the same model
and prompt, and records the provider's own token usage per turn:

    grep     – bash + read_file
    rhumb    – bash + read_file + rhumb_query
    graphify – bash + read_file + graphify_query

Phase 1 (``measure.py``) is the deterministic proxy. This is the arm that turns
it into a real cost claim, so run it before publishing a number.

Requires the Anthropic SDK (not a repo dependency):

    uv run --with anthropic python bench/token_economics/agent_bench.py \
        --task-set bench/token_economics/tasks.json \
        --repo helix-dashboard=/path/to/helix/dashboard \
        --graphify-graph /path/to/graph.json \
        --model claude-sonnet-4-5 --runs 3 --out /tmp/agent-bench.jsonl

Set ANTHROPIC_API_KEY. Use --dry-run to print the plan without calling the API.
Run each arm against a fresh checkout: the agent may leave notes, and the
read_file/bash tools are confined to the repo root.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
import time
from pathlib import Path

ARMS = ("grep", "rhumb", "graphify")
MAX_OUTPUT_CHARS = 30_000  # a tool result is a context read; cap runaway output

SYSTEM = (
    "You are a senior frontend engineer working in an unfamiliar repository. "
    "Answer with evidence, never a guess. Do not edit any file. "
    "When you have the answer, call the submit_answer tool with the repo-relative "
    "file and the function or component where the capture belongs. Do not answer "
    "in prose. If the code does not exist, call submit_answer with an empty file "
    "and say why in reason."
)

# Each arm is used the way its own docs tell an agent to use it. Without this,
# the model defaults to grep and the arm measures "tool available", not "tool
# deployed" — which is still a useful number, but it is a different one.
ARM_HINTS = {
    "grep": "Start from the repository itself: use bash (grep/find) and read_file.",
    "rhumb": (
        "Start with the rhumb_query tool. Treat its top result as the answer unless "
        "it returns no files. Use bash/read_file only to confirm the exact line."
    ),
    "graphify": (
        "Start with the graphify_query tool. Treat its top result as the answer unless "
        "it returns nothing relevant. Use bash/read_file only to confirm the exact line."
    ),
}


def task_prompt(task: dict) -> str:
    return (
        f"Add an analytics capture for this activation moment: {task['question']}. "
        "Find the single best place to call capture(). Do not edit any file. "
        "Return the file and symbol where the capture belongs."
    )


def tool_specs(arm: str) -> list[dict]:
    tools = [
        {
            "name": "bash",
            "description": "Run a shell command in the repository root (grep, find, wc, ...).",
            "input_schema": {
                "type": "object",
                "properties": {"command": {"type": "string"}},
                "required": ["command"],
            },
        },
        {
            "name": "read_file",
            "description": "Read a repo-relative file, optionally a 1-based line range.",
            "input_schema": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "start_line": {"type": "integer"},
                    "end_line": {"type": "integer"},
                },
                "required": ["path"],
            },
        },
    ]
    if arm == "rhumb":
        tools.append(
            {
                "name": "rhumb_query",
                "description": "Ask Rhumb where a concept lives. Returns ranked files with symbols and score.",
                "input_schema": {
                    "type": "object",
                    "properties": {"question": {"type": "string"}},
                    "required": ["question"],
                },
            }
        )
    if arm == "graphify":
        tools.append(
            {
                "name": "graphify_query",
                "description": "Query the repository knowledge graph built by graphify.",
                "input_schema": {
                    "type": "object",
                    "properties": {"question": {"type": "string"}},
                    "required": ["question"],
                },
            }
        )
    tools.append(
        {
            "name": "submit_answer",
            "description": "Finish the task with the location where the capture belongs.",
            "input_schema": {
                "type": "object",
                "properties": {
                    "file": {"type": "string", "description": "repo-relative path, or empty string if it does not exist"},
                    "symbol": {"type": "string"},
                    "reason": {"type": "string"},
                },
                "required": ["file"],
            },
        }
    )
    return tools


class Sandbox:
    def __init__(self, repo: Path, arm: str, graphify_graph: Path | None, rhumb_cmd: list[str]):
        self.repo = repo
        self.arm = arm
        self.graphify_graph = graphify_graph
        self.rhumb_cmd = rhumb_cmd

    def _run(self, cmd: list[str], shell: bool = False) -> str:
        try:
            proc = subprocess.run(
                cmd,
                cwd=self.repo,
                shell=shell,
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return "error: command timed out"
        out = (proc.stdout or "") + (proc.stderr or "")
        if len(out) > MAX_OUTPUT_CHARS:
            out = out[:MAX_OUTPUT_CHARS] + f"\n[truncated at {MAX_OUTPUT_CHARS} chars]"
        return out or f"exit {proc.returncode}"

    def call(self, name: str, args: dict) -> str:
        if name == "bash":
            return self._run(args["command"], shell=True)
        if name == "read_file":
            path = (self.repo / args["path"]).resolve()
            if not str(path).startswith(str(self.repo.resolve())):
                return "error: path escapes the repository"
            if not path.is_file():
                return f"error: not a file: {args['path']}"
            lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
            start = max(1, int(args.get("start_line") or 1))
            end = min(len(lines), int(args.get("end_line") or len(lines)))
            body = "\n".join(f"{n}: {lines[n - 1]}" for n in range(start, end + 1))
            if len(body) > MAX_OUTPUT_CHARS:
                body = body[:MAX_OUTPUT_CHARS] + "\n[truncated]"
            return body
        if name == "rhumb_query":
            cmd = self.rhumb_cmd + [
                str(self.repo),
                "--query",
                args["question"],
                "--kind",
                "file",
                "--format",
                "text",
            ]
            return self._run(cmd)
        if name == "graphify_query":
            if self.graphify_graph is None:
                return "error: no graph configured"
            return self._run(
                ["graphify", "query", args["question"], "--graph", str(self.graphify_graph)]
            )
        return f"error: unknown tool {name}"


def parse_answer(text: str) -> dict | None:
    """Last JSON object carrying a ``file`` key — models often narrate first."""
    for match in reversed(re.findall(r"\{[^{}]*\}", text, flags=re.DOTALL)):
        try:
            candidate = json.loads(match)
        except json.JSONDecodeError:
            continue
        if "file" in candidate:
            return candidate
    return None


def score_answer(answer: dict | None, task: dict) -> dict:
    expect = task.get("expect", "hit")
    file = ((answer or {}).get("file") or "").strip() or None
    truth = set(task.get("ground_truth", []))
    if expect == "abstain":
        return {"correct": file is None, "file": file}
    return {"correct": file in truth, "file": file, "expected": sorted(truth)}


def run_arm(client, model: str, max_tokens: int, task: dict, arm: str, sandbox: Sandbox) -> dict:
    messages: list[dict] = [{"role": "user", "content": task_prompt(task)}]
    tools = tool_specs(arm)
    usage = {"input_tokens": 0, "output_tokens": 0, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}
    turns = 0
    tool_calls: list[dict] = []
    texts: list[str] = []
    answer: dict | None = None
    started = time.perf_counter()

    for _ in range(12):
        turns += 1
        response = client.messages.create(
            model=model,
            max_tokens=max_tokens,
            system=SYSTEM + " " + ARM_HINTS[arm],
            tools=tools,
            messages=messages,
        )
        for key in usage:
            usage[key] += getattr(response.usage, key, 0) or 0
        # Send back only the fields the API accepts on input; model_dump() can
        # carry response-only fields (citations, parsed output, ...).
        replay = []
        for block in response.content:
            if block.type == "text":
                replay.append({"type": "text", "text": block.text})
            elif block.type == "tool_use":
                replay.append(
                    {"type": "tool_use", "id": block.id, "name": block.name, "input": dict(block.input)}
                )
        messages.append({"role": "assistant", "content": replay})
        texts.append("".join(block.text for block in response.content if block.type == "text"))
        tool_uses = [block for block in response.content if block.type == "tool_use"]
        if not tool_uses:
            break
        results = []
        for block in tool_uses:
            if block.name == "submit_answer":
                answer = dict(block.input)
                continue
            output = sandbox.call(block.name, dict(block.input))
            tool_calls.append(
                {
                    "name": block.name,
                    "arg": json.dumps(dict(block.input))[:160],
                    "result_bytes": len(output),
                }
            )
            results.append(
                {"type": "tool_result", "tool_use_id": block.id, "content": output}
            )
        if answer is not None:
            break
        messages.append({"role": "user", "content": results})

    if answer is None:
        answer = parse_answer("\n".join(texts))
    return {
        "arm": arm,
        "task": task["id"],
        "model": model,
        "turns": turns,
        "usage": usage,
        "duration_s": round(time.perf_counter() - started, 1),
        "answer": answer,
        "final_text": texts[-1][:2000] if texts else "",
        "tool_calls": tool_calls,
        "score": score_answer(answer, task),
    }


def cost_of(usage: dict, prices: dict) -> float:
    return round(
        usage["input_tokens"] / 1e6 * prices.get("input", 0)
        + usage["output_tokens"] / 1e6 * prices.get("output", 0)
        + usage.get("cache_read_input_tokens", 0) / 1e6 * prices.get("cache_read", 0)
        + usage.get("cache_creation_input_tokens", 0) / 1e6 * prices.get("cache_write", 0),
        4,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--task-set", type=Path, required=True)
    parser.add_argument("--repo", action="append", default=[], metavar="NAME=PATH")
    parser.add_argument("--graphify-graph", type=Path, default=None)
    parser.add_argument("--rhumb-cmd", default=None)
    parser.add_argument("--model", default=os.environ.get("RHUMB_BENCH_MODEL"))
    parser.add_argument("--prices", type=Path, default=None, help="JSON per-Mtok prices")
    parser.add_argument("--runs", type=int, default=1)
    parser.add_argument("--max-tokens", type=int, default=2048)
    parser.add_argument("--arms", default=",".join(ARMS))
    parser.add_argument("--task", action="append", default=[], help="only these task ids")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args(argv)

    repos = {}
    for item in args.repo:
        name, _, path = item.partition("=")
        repos[name] = Path(path).expanduser().resolve()
    rhumb_cmd = [args.rhumb_cmd] if args.rhumb_cmd else ["rhumb"]
    prices = json.loads(args.prices.read_text()) if args.prices else {}

    spec = json.loads(args.task_set.read_text(encoding="utf-8"))
    tasks = [task for task in spec["tasks"] if task["repo"] in repos]
    if args.task:
        wanted = set(args.task)
        tasks = [task for task in tasks if task["id"] in wanted]
    arms = [arm.strip() for arm in args.arms.split(",") if arm.strip()]

    if args.dry_run or not args.model:
        print("dry run — no API calls")
        print(f"  model: {args.model or '<set --model or RHUMB_BENCH_MODEL>'}")
        print(f"  arms:  {', '.join(arms)}")
        for task in tasks:
            print(f"  task:  {task['id']} -> {task['ground_truth']}")
        print(f"  runs:  {args.runs} x {len(tasks)} tasks x {len(arms)} arms")
        return 0 if args.dry_run else 2

    try:
        import anthropic
    except ImportError:
        print("error: anthropic is not installed. Run with: uv run --with anthropic python ...", file=sys.stderr)
        return 2

    client = anthropic.Anthropic()
    records = []
    for task in tasks:
        sandbox = Sandbox(repos[task["repo"]], "grep", args.graphify_graph, rhumb_cmd)
        for arm in arms:
            sandbox.arm = arm
            for run in range(args.runs):
                record = run_arm(client, args.model, args.max_tokens, task, arm, sandbox)
                record["run"] = run
                record["cost_usd"] = cost_of(record["usage"], prices) if prices else None
                records.append(record)
                print(
                    f"{task['id']:<22} {arm:<9} run={run} "
                    f"in={record['usage']['input_tokens']:>7,} "
                    f"out={record['usage']['output_tokens']:>5,} "
                    f"turns={record['turns']} correct={record['score']['correct']}",
                    file=sys.stderr,
                )

    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        with args.out.open("w", encoding="utf-8") as handle:
            for record in records:
                handle.write(json.dumps(record) + "\n")
        print(f"wrote {args.out}", file=sys.stderr)
    else:
        print(json.dumps(records, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
