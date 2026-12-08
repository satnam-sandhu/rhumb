# Token economics benchmark

Two phases, one claim.

| File | Purpose |
|---|---|
| `tasks.json` | Instrumentation questions, grep terms, ground-truth files |
| `measure.py` | Deterministic payload cost (grep vs Rhumb vs Graphify) — no model |
| `agent_bench.py` | Model-in-the-loop run; the authoritative number |
| `summarize.py` | Aggregates the JSONL: total tokens, cost, tokens per correct answer |
| `prices.example.json` | Per-Mtok price template — fill and date it |

Method, caveats, and the rules for quoting a number live in
[`docs/token-economics.md`](../../docs/token-economics.md).

```bash
# deterministic proxy
uv run python bench/token_economics/measure.py \
  --task-set bench/token_economics/tasks.json \
  --repo helix-dashboard=/path/to/helix/dashboard \
  --graphify-graph /tmp/gf-dashboard/graphify-out/graph.json

# model loop (needs ANTHROPIC_API_KEY)
uv run --with anthropic python bench/token_economics/agent_bench.py \
  --task-set bench/token_economics/tasks.json \
  --repo helix-dashboard=/path/to/helix/dashboard \
  --graphify-graph /tmp/gf-dashboard/graphify-out/graph.json \
  --model <current-model-id> --prices bench/token_economics/prices.example.json

# aggregate: total tokens, total cost, tokens per correct answer
uv run python bench/token_economics/summarize.py /tmp/agent-bench.jsonl --markdown
```

Never measure Graphify against a stale graph. Rebuild it at the same commit
(`graphify extract <repo> --code-only --no-cluster --out /tmp/gf-dashboard`)
and note the commit in the output.
