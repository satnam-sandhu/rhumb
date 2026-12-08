# Token economics — discovery cost of an instrumentation task

**Status:** measured pilot. One production repo, four tasks, one model, three runs
per cell. Big enough to quote with the caveats below; not big enough to call a
law.

## The task

An agent is asked to instrument a known activation moment, in plain words:

> Add an analytics capture for when a user starts a Product Health investigation.

To place the capture it must find the code that owns that moment. Everything
else (writing the call, formatting) is identical across tools, so the difference
is **what the agent pulls into context to find the right line**.

Three retrieval surfaces, used the way their own docs tell an agent to use them:

| Arm | Surface |
|---|---|
| `grep` | bash (`grep`/`find`) + `read_file` — no tool |
| `graphify` | `graphify query "<question>" --graph graph.json` — start here, then verify |
| `rhumb` | `rhumb <repo> --query "<question>" --kind file --format text` — start here, then verify |

The instruction is symmetric: *"Start with X. Treat its top result as the answer
unless it returns nothing relevant. Use bash/read only to confirm the exact
line."* Without that, the model defaults to grep and the arm measures "tool
available", not "tool deployed".

## Repo and versions

| | |
|---|---|
| Repo | Helix dashboard — production TanStack Router app, 43 routes, 457 files under `src/` |
| Commit | `0d4277d3` (cwd-clean; run on a throwaway copy) |
| Model | `claude-sonnet-5-5`, 3 runs per cell |
| Rhumb | `0.1.0`, `--format text`, `model2vec+lexical` |
| Graphify | `graphifyy 0.9.123`, fresh code-only graph at the same commit (4183 nodes, 5.0 MB, 2.9 s build, `--no-cluster`), default 2,000-token query budget |
| Token accounting | provider `usage` per turn: `input + cache_read + cache_write + output` |
| Price | $2 / $10 per Mtok in/out, cache read $0.10 (Sonnet 5.5, 2026-12-08) |

The repo is private, so a reader cannot rerun these exact numbers; the **method**
is reproducible. Point `measure.py` / `agent_bench.py` at any supported checkout
(the TanStack kitchen-sink is the public stand-in) with a task set that names its
own ground truth.

> **Freshness matters.** The graph checked into that repo was built 27 commits
> earlier and did not contain `StartActivationButton` at all. Measuring against
> it made Graphify look far worse than it is. Rebuild before measuring, and
> record the commit.

## End-to-end results (model in the loop)

Total tokens = every prompt token billed plus output. All runs answered
correctly, so this is pure cost, not a speed/accuracy trade.

| Task | grep / read | Graphify | Rhumb |
|---|---:|---:|---:|
| Product Health investigation started | 14,157 | 19,547 | **6,698** |
| Aha page | 18,682 | 13,398 | **8,687** |
| Start Activation button | 40,861 | 28,515 | **23,825** |
| Negative control ("kubernetes deployment") | 11,437 | 27,225 | **8,333** |

| Arm | Total tokens | Total cost | Tokens per correct answer |
|---|---:|---:|---:|
| grep / read | 85,137 | $0.2041 | 25,333 |
| Graphify | 88,685 | $0.2016 | 23,161 |
| **Rhumb** | **47,543** | **$0.1178** | **11,339** |

- Rhumb vs grep: **44% fewer tokens, 42% cheaper, 55% fewer per correct answer.**
- Rhumb vs Graphify: **46% fewer tokens, 42% cheaper, 51% fewer per correct answer.**
- Graphify's query result (~1.6–2 K tokens per call, by design) is cheaper than
  reading the grep hit set, but its traversal still leaves the model more to
  reason over than Rhumb's five ranked files.
- The negative control is the widest gap: Rhumb abstains in ~8 K total, Graphify
  spends ~27 K returning plausible neighbours for a question with no answer.

Cost is linear in tokens at a fixed model, so the token delta *is* the cost
delta; the dollar column is just the token total times the dated rate.

## What the tool returns (deterministic, no model)

Discovery payload only — the bytes each surface hands the agent, tests and
fixtures excluded. `rank` is where the ground-truth file appears.

| Task | grep hit set (files) | Graphify | Rhumb | rhumb rank | graphify rank |
|---|---:|---:|---:|---:|---:|
| Product Health start | 44,215 (11) | 1,668 | **347** | 1 | 1 |
| Aha page | 189,876 (59) | 1,647 | **324** | 1 | 1 |
| Start Activation button | 1,086 (2) | 1,646 | **321** | 1 | 3 |
| Negative control | 0 | 1,803 | **49** (abstains) | — | none |

On the three hit tasks both graph tools returned a correct file, so the payload
gap is not an accuracy artifact: Graphify's traversal costs ~5× Rhumb's five
ranked files at the same correctness (and ranks the Activation-button file third,
not first).

This is why the end-to-end saving is 44% and not 99%: the tool result shrinks
~5× vs Graphify at equal correctness and ~130–590× vs the raw grep hit set, but
a careful agent still spends 6–24 K tokens confirming the edit site. Quote the payload number and the
task number as **different claims**.

## What the first run got wrong (kept as method warnings)

1. **Single-file ground truth was wrong.** On "Aha page", 12/12 runs across all
   three arms chose the route component `project.$projectId.aha.tsx`; the label
   said `AhaScreen.tsx`. When every arm agrees against the label, the label is
   the bug. `tasks.json` now accepts every defensible site, preferred first.
2. **Optional tools are not deployed tools.** With `rhumb_query` merely
   available, the model grepped anyway. Per-arm steering is what makes the arm a
   test of the tool.
3. **Prose answers broke scoring.** The model wrote a good Markdown answer
   instead of the requested JSON. The harness now requires a `submit_answer`
   tool call, and logs every tool call so arm usage is auditable.
4. **Never measure against a stale graph.** See above.

## What this does not prove

1. **One repo, one framework, four tasks.** A pilot. Add a public repo, a larger
   app, and 10–20 questions including negative controls before generalising.
2. **These tasks are Rhumb-shaped.** "Find the activation site" is locate. A
   `what calls X` / dependency-impact question is Graphify's lane and would
   likely put it ahead; include one in any published table.
3. **Prompt and phrasing move the result.** "where is the aha page" and "where
   is the aha screen component defined" do not produce the same answer. Freeze
   the question text per task and keep it identical across arms.
4. **`--format text` is load-bearing.** The JSON envelope for the first task is
   11.9 KB vs 1.4 KB of text; an agent pays for the envelope, so quote the
   surface you recommend.
5. **Verification dominates.** Most of every arm's spend is the model reasoning
   and re-reading, not the tool result. A skill that tells an agent to trust the
   top result and edit immediately would widen the saving; measure that
   separately rather than assuming it.

## Reproduce

```bash
# 1. Deterministic payload comparison (no model, ~11 s)
uv run python bench/token_economics/measure.py \
  --task-set bench/token_economics/tasks.json \
  --repo helix-dashboard=/path/to/helix/dashboard \
  --graphify-graph /tmp/gf-dashboard/graphify-out/graph.json \
  --out /tmp/token-economics.json

# 2. Fresh Graphify graph at the same commit
graphify extract /path/to/helix/dashboard --code-only --no-cluster --out /tmp/gf-dashboard

# 3. Model in the loop (needs ANTHROPIC_API_KEY)
uv run --with anthropic python -u bench/token_economics/agent_bench.py \
  --task-set bench/token_economics/tasks.json \
  --repo helix-dashboard=/path/to/helix/dashboard \
  --graphify-graph /tmp/gf-dashboard/graphify-out/graph.json \
  --rhumb-cmd "$PWD/.venv/bin/rhumb" \
  --model claude-sonnet-5-5 \
  --prices bench/token_economics/prices.example.json \
  --runs 3 --out /tmp/agent-bench.jsonl

# 4. Aggregate to the table
uv run python bench/token_economics/summarize.py /tmp/agent-bench.jsonl --markdown
```

Every run records the provider's `usage` object, the tool calls it made, and the
cost at the supplied prices.

## Rules for the README claim

- Publish **total tokens and cost together**; cost is tokens × price, so never
  quote one without the other.
- Publish a **range across tasks**, never the best row.
- Always print the **task, repo shape, model/version, and date** next to it.
- Include the task where Rhumb does **not** win.
- Say "discovery/task cost", not "the agent is N× cheaper"; the edit is shared.
- If the agent-loop numbers disagree with the payload proxy, the agent loop wins.
