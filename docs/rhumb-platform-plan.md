# Rhumb platform plan — current state, target, and wave plan

**Status:** planning
**Purpose:** define what Rhumb is today, what it becomes, and the ordered waves that get there without a big-bang rewrite.
**Related detail:** [`rhumb-semantic-query-plan.md`](./rhumb-semantic-query-plan.md) (query/envelope design).

## 1. Rhumb today

### 1.1 Product

Rhumb is a Python 3.11+ library and CLI that builds **static user-journey graphs from frontend source**:

- detect frontend frameworks from `package.json` (monorepo-aware)
- extract routes from config ASTs, filesystem routes, or generated route trees
- scan navigation (`Link`, `navigate`, `redirect`, nav config)
- enumerate concrete paths and group them by **end route**
- report unresolved targets as **gaps** instead of guessing

It does not run the app, does not require a browser, and has no LLM in the extract path.

### 1.2 What it extracts

| Entity | Today |
|---|---|
| Framework detection | React Router, TanStack Router, Expo Router; detects Next, Remix, Angular, Vue Router, SvelteKit, Vite+React |
| Routes | URL path, component, source file/line, layout, confidence, source kind |
| Navigation edges | `link`, `navigate`, `nav_config`, `redirect`, `filesystem`, `anchor` |
| Journey paths | Ordered route steps from a start route, capped at depth 5 / 40 paths |
| End-route map | `ends`: destination → inbound paths |
| Gaps | Unresolved targets, parse misses, dynamic nav |
| Events | **None** — `--instrument` is a stub |
| Semantic query | **None** |
| Code graph | **None** beyond route/nav extraction |
| Runtime validation | **None** |

### 1.3 Interfaces today

```bash
rhumb ./my-app --journey          # JSON: projects → ends + gaps
rhumb ./my-app --journey -v       # detail on stderr
rhumb ./my-app --instrument       # stub
```

```python
from rhumb import extract_end_routes, extract_journeys, analyze

result = extract_end_routes("./my-app")   # dict
graphs = extract_journeys("./my-app")     # list[JourneyGraph]
ctx = analyze("./my-app")                 # AnalysisContext
```

### 1.4 Output today

```json
{
  "projects": [
    {
      "framework": "tanstack-router",
      "root": "shop",
      "ends": {
        "/checkout": [
          ["/search", "/product-details", "/cart", "/checkout"],
          ["/search", "/cart", "/checkout"]
        ]
      },
      "gaps": [
        {
          "message": "nav target not in route tree: /legacy",
          "source_file": "src/layout/AppSidebar.tsx",
          "source_line": 48,
          "confidence": "medium"
        }
      ]
    }
  ]
}
```

### 1.5 Architecture today

```
src/rhumb/
  analysis.py            scan files, AnalysisContext
  framework.py           package.json detection, monorepo roots, SKIP_DIRS
  journey.py             extract_journeys / extract_end_routes / CLI journey printer
  cli.py                 argparse: --journey / --instrument
  instrument.py          stub
  journeys/
    types.py             JourneyGraph, RouteNode, NavEdge, JourneyGap, JourneyPath
    base.py              JourneyExtractor protocol
    registry.py          framework id → extractor
    parse_js.py          shared tree-sitter JS/TS parsing
    paths.py             build_journeys, journeys_by_end, envelope
    react_router.py      live plugin
    tanstack_router.py   live plugin
    expo_router.py       live plugin
    vue_router.py        stub
    sveltekit.py         stub
```

Key invariants:

- Framework id → plugin registry; new frameworks do not fork `paths.py`.
- `parse_js` owns shared JS/TS parsing; SFC parsers stay in plugins.
- Path enumeration and the JSON envelope are framework-agnostic.
- Gaps are a product decision: unresolved is better than silently wrong.
- `rhumb/journey.py` (singular) is orchestration, not a plugin.

### 1.6 Verification today

- 50 pytest tests.
- CI: `uv sync --group dev` + `uv run pytest -q`.
- Publish to PyPI on GitHub release.
- `examples/tanstack-kitchen-sink/` checked-in output.
- No lint/typecheck config committed.

### 1.7 Limits today

- One start route per `build_journeys` call; depth/path caps.
- `ends` only reflects that start.
- Dynamic navigation becomes a gap.
- Cross-package deep links are not resolved.
- Auth/permission branches are not modeled.
- No event extraction.
- No natural-language query.
- No code graph, impact analysis, or runtime validation.
- No MCP server, agent skill, HTTP API, or persistent cache.
- Framework support: React Router, TanStack, Expo; Vue/SvelteKit stubs; Next/Remix/Angular detection only.

## 2. Rhumb target

### 2.1 One-sentence target

**Rhumb becomes a deterministic, evidence-first graph engine that answers natural-language questions about how users reach events and routes, what depends on what, and what could not be resolved — usable from Python, the CLI, MCP, and a coding-agent skill.**

### 2.2 What it becomes

| Layer | Target |
|---|---|
| Graph | Journey graph + event graph + JS/TS code graph |
| Query | Intent classification + capability planner + hybrid retrieval |
| Evidence | Every result carries file/line, analyzer, method, confidence |
| Output | One universal envelope: `intent`, `answer`, `results`, `capabilities`, `unresolved`, `gaps` |
| Surfaces | Python library, CLI, NitroStack MCP server, agent skill |
| Runtime | Optional Playwright adapter; never required for static answers |
| Adapters | Semble, StakGraph, code-graph-rag, PostHog, flisk, optional |
| LLM | None in core; the coding agent explains from evidence |
| Packaging | Core stays small; MCP server is a monorepo project in v1 |

### 2.3 Query intents

| Intent | Answer |
|---|---|
| `funnel` | What paths lead to this route or event? |
| `locate` | Where are the routes/events/files/symbols for this concept? |
| `architecture` | What calls/imports/renders what? |
| `impact` | What breaks if I change this symbol/file/route/event? |
| `runtime` | Which routes are reachable, orphaned, or dead ends? |

### 2.4 Surfaces

| Surface | Role |
|---|---|
| Python import | Source of truth for apps, tests, CI |
| CLI | Human/CI/agent entry point; JSON by default, text optional |
| MCP | NitroStack Python server; stdio default, HTTP opt-in |
| Skill | Agent behavior contract: when to call Rhumb, how to cite evidence |

### 2.5 Non-goals

- Prose answers or explanations in the core.
- General-purpose code RAG or chat.
- Runtime analytics platform.
- Full multi-language call graph in v1 (JS/TS native; adapters for others).
- Cross-package monorepo call/link resolution in v1.
- Public HTTP service by default.
- Replacing PostHog, Sourcegraph, Potpie, or Semble.

## 3. What stays vs what changes

| Stays | Changes |
|---|---|
| No runtime required for core answers | Optional runtime adapter |
| Gaps over silent wrongness | Gaps appear in the universal envelope |
| Deterministic output | Determinism contract formalized |
| Framework plugin registry | New code/event capabilities use the same adapter mindset |
| `--journey` and existing APIs | New `--query` mode and envelope; existing behavior frozen |
| Core install stays lean | Vectors, runtime, MCP, and adapters are optional |
| Tree-sitter hot path | Optional TypeScript resolver for exact cross-file calls |

Backward compatibility rule: `--journey`, `extract_end_routes`, `extract_journeys`, and `JourneyGraph` keep working. The new envelope is additive and versioned with `schema_version`.

## 4. Capability matrix

| Capability | Today | Introduced | Notes |
|---|---|---|---|
| Route/nav graph | Yes | existing | RR, TanStack, Expo |
| Journey paths + gaps | Yes | existing | one start, capped |
| Universal query envelope | No | Wave 1 | `intent`, `answer`, `results`, `capabilities` |
| Funnel from route | No | Wave 1 | existing `ends` + bounded all-entry scope |
| Event extraction | No | Wave 2 | PostHog/Segment/Firebase/custom |
| Event→route linking | No | Wave 2 | page/layout/component evidence |
| Activation funnel from event | No | Wave 2 | exact/lexical target |
| Semantic locate | No | Wave 3 | model2vec + BM25 + RRF |
| Natural-language target resolution | No | Wave 3 | “user paying” → event/route |
| Python library + CLI query | No | Wave 1 | core surfaces |
| NitroStack MCP server | No | Wave 4 | Python SDK, stdio default |
| Agent skill + installer | No | Wave 4 | OpenCode/Cursor/Claude/Codex |
| Code graph: symbols/imports/local calls | No | Wave 5 | native JS/TS |
| Architecture intent | No | Wave 5 | callers/callees/imports |
| Impact intent (local) | No | Wave 5 | reverse reachability |
| Full cross-file call graph | No | Wave 6 | hybrid TS resolver |
| Impact intent (cross-file) | No | Wave 6 | exact/resolved/inferred |
| Runtime validation | No | Wave 7 | Playwright, opt-in |
| External adapters | No | Wave 8 | Semble, StakGraph, PostHog, etc. |
| Persistent cache | No | Wave 3/5 | model/index/graph caches |
| Performance budgets | No | Wave 8 | measured, not guessed |

## 5. Wave plan

Rules for every wave:

1. The previous wave's exit criteria must pass.
2. The wave must be independently demonstrable.
3. The wave adds capability status to the envelope; unavailable is explicit.
4. No wave may silently change a previous wave's output contract.
5. Tests and docs ship with the wave, not after it.
6. If the wave exceeds its budget, cut scope, not correctness.

### Wave 0 — Baseline and contract freeze

**Goal:** protect what works today before adding anything.

**Adds:**
- Golden snapshots for existing `--journey` output on React Router, TanStack, and Expo fixtures.
- Regression tests for `ends`, `gaps`, and monorepo detection.
- Documented current-vs-target (this file).
- Freeze existing public API behavior.

**Out of scope:** new user-facing features.

**Deliverables:**
- Golden fixtures and tests.
- `AGENTS.md`/README note that current behavior is frozen by tests.
- Baseline performance measurement for current extraction.

**Exit criteria:**
- All existing tests + new golden tests pass.
- No change to `--journey` output.
- Baseline timings recorded.

**Demo:** `uv run rhumb <fixture> --journey` matches the golden snapshot.

---

### Wave 1 — Funnel from a route + universal query contract

**Goal:** answer “what leads to this route?” from the existing graph.

**Adds:**
- Universal envelope v1: `schema_version`, `intent`, `answer`, `results`, `capabilities`, `unresolved`, `gaps`.
- `query_funnel(path, route, scope=...)` library API.
- CLI: `rhumb ./app --query "what leads to /checkout"` and `--intent funnel --target /checkout`.
- Bounded `all_entries` scope, `from`, `default`.
- `--top-k`, `--format json|text`, `--fail-on-empty`.
- Evidence rows: source file/line, analyzer, method, confidence.

**Out of scope:** events, vectors, code graph, MCP, runtime.

**Deliverables:**
- `src/rhumb/query/` package skeleton.
- Envelope JSON Schema (`schema/query-envelope.v1.json`).
- Funnel tests: default, from, all_entries, no inbound, caps/truncation.
- CLI tests and text renderer.

**Exit criteria:**
- Route funnel works on all three supported frameworks.
- Empty results and unavailable scopes are explicit.
- Envelope schema validates in tests.
- Existing `--journey` unchanged.

**Demo:** `rhumb ./shop --query "what leads to /checkout?"` returns paths and gaps.

---

### Wave 2 — Event graph + activation funnels

**Goal:** answer “what leads to this event?” with evidence.

**Adds:**
- Event extraction: PostHog, Segment, Firebase, custom `--event-call`.
- Import bindings, aliases, string constants, object constants, one-hop barrels.
- Event→route linking by page file, layout, component stem; all candidates returned.
- Dedupe and `unresolved` for dynamic names.
- Funnel target can be an event.
- Lexical/alias target resolution for event names.

**Out of scope:** semantic vectors, code graph, runtime.

**Deliverables:**
- `src/rhumb/events.py`.
- Event detector and linking tests.
- Activation funnel fixture with a real event pattern.
- `funnel` MCP-ready contract (not yet exposed).

**Exit criteria:**
- PostHog/Segment/Firebase/custom fixtures pass.
- Dynamic names never guessed.
- Event→route links carry method and confidence.
- Activation funnel works with exact and lexical targets.

**Demo:** `rhumb ./shop --query "what leads to payment_completed?"` returns routes/events and paths.

---

### Wave 3 — Semantic locate + natural-language target resolution

**Goal:** make “my activation event is user paying” work without an LLM.

**Adds:**
- model2vec static embeddings + BM25 + RRF.
- Per-kind absolute relevance gate, calibrated on a held-out set.
- `query_locate` for files/routes/events/symbols.
- Natural-language target resolution for funnels.
- Golden evaluation per intent; Semble benchmark.
- Optional model/cache extra.

**Out of scope:** code graph, runtime, MCP.

**Deliverables:**
- `query/index.py`, `query/model.py`, `query/cache.py`.
- Calibration script and golden query set.
- Typo/no-match/ambiguity tests.
- Benchmark against Semble; adopt or keep native.

**Exit criteria:**
- Route/event top-1 ≥ 0.7 and top-3 ≥ 0.9 on the acceptance set.
- File top-3 ≥ 0.8.
- Zero false positives on empty-expected queries.
- No-match returns empty results, not a forced top-1.
- Semble decision recorded.

**Demo:** `rhumb ./shop --query "my activation event is user paying"` resolves and returns funnels.

---

### Wave 4 — NitroStack MCP server + agent skill

**Goal:** expose Waves 1–3 to coding agents.

**Adds:**
- NitroStack Python project under `mcp-server/`, scaffolded with `nitrostack-py init` and generated modules/tools/services/guards.
- Tools: `query`, `funnel`, `locate`.
- Resources: `rhumb://projects`, `rhumb://schema/query-envelope`.
- Prompts: `rhumb_explain_funnel`.
- Guards: workspace path allowlist, local-only, API key for HTTP.
- stdio default; HTTP opt-in.
- Skill installer: `rhumb-mcp install --agent opencode|cursor|claude|codex`.
- Contract tests against the envelope schema.

**Out of scope:** impact/runtime tools, code graph.

**Deliverables:**
- `mcp-server/` monorepo project (not published).
- `skills/rhumb/SKILL.md` + `/rhumb` command.
- NitroStack in-process tool tests.
- stdio smoke test with two clients.
- License gate for the NitroStack Python SDK; TypeScript fallback plan.

**Exit criteria:**
- `nitrostack-py validate` passes.
- `nitrostack-py pack` succeeds (monorepo artifact only).
- Tool outputs validate against the envelope schema.
- Skill installer writes a working skill/command.
- An agent can answer a funnel question using tool evidence.

**Demo:** ask an agent “what leads to payment?” and it calls `funnel`, then cites paths.

---

### Wave 5 — Code graph: symbols, imports, local calls

**Goal:** answer architecture and local impact questions.

**Adds:**
- Native JS/TS code graph: files, symbols, imports, route→component, event→source, same-file/local call edges.
- `architecture` intent: callers/callees/imports/renders.
- `impact` intent at symbol/file/route/event level.
- Confidence: exact/resolved/inferred/external; evidence chains.
- Cache by file content hash.

**Out of scope:** full cross-file call resolution, runtime.

**Deliverables:**
- `src/rhumb/codegraph/`.
- Architecture and impact tests.
- MCP `impact`/`graph` tools behind a feature flag.
- Performance baseline for the code graph.

**Exit criteria:**
- Impact on a fixture returns affected routes/events with chains.
- Inferred edges are labeled; no false “exact”.
- MCP tools validate against the envelope.
- Graph build meets the measured budget.

**Demo:** `rhumb ./app --query "what breaks if I change Checkout?"` returns local impact.

---

### Wave 6 — Full cross-file call graph + TypeScript resolver

**Goal:** make impact answers cross-file and trustworthy.

**Adds:**
- TypeScript language service resolution (optional Node), path aliases, barrels, aliased imports.
- Cross-file `calls` edges with exact/resolved/inferred confidence.
- Cross-file impact reachability and chains.
- Fallback to local graph when Node/TS is unavailable.
- Performance/caching for large repos.

**Out of scope:** multi-language native graphs, runtime.

**Deliverables:**
- `codegraph/resolver_ts.py` + Node bridge.
- M0a spike acceptance: path alias, barrel, cross-file call, impact chain.
- Benchmark and fallback tests.
- MCP impact depth support.

**Exit criteria:**
- Fixture with path alias + barrel + cross-file call resolves correctly.
- Impact chain shows evidence for every edge.
- Node-missing fallback is explicit.
- Performance budget passes or the scope narrows to local graph + adapters.

**Demo:** `rhumb ./app --query "impact of changing src/pages/Checkout.tsx"` returns cross-file affected routes/events/symbols.

---

### Wave 7 — Runtime validation adapter

**Goal:** answer reachability/orphan/dead-end questions for a running app.

**Adds:**
- Native Playwright adapter, opt-in.
- `--runtime --url http://localhost:3000`.
- Visit static routes; collect links, redirects, 404s, console errors, final URLs.
- Compare static vs runtime; report orphans/dead ends/unreachable.
- `runtime_state` results and capability status.
- MCP `runtime` tool.
- Security: loopback only by default; explicit opt-in for remote.

**Out of scope:** making runtime required for any static query.

**Deliverables:**
- `src/rhumb/runtime/`.
- Fixture app with a known orphan and dead end.
- Static fallback tests.
- MCP runtime tool + health check.

**Exit criteria:**
- Runtime findings match the fixture.
- Disabled runtime returns static reachability + `unavailable`.
- No browser launches during normal static queries.
- Local-only default enforced.

**Demo:** `rhumb ./app --query "which routes are unreachable?" --runtime --url ...` returns runtime states.

---

### Wave 8 — Adapters, hardening, release

**Goal:** make the platform extensible and shippable.

**Adds:**
- Optional adapters: Semble (locate), StakGraph/code-graph-rag (multi-language graph), PostHog (runtime funnels), flisk (event coverage benchmark).
- Capability registry and adapter contract tests.
- Performance hardening, cache tuning, docs.
- Per-intent evaluation suite.
- Release checklist and versioning policy.
- Decision on publishing `rhumb-mcp` later.

**Out of scope:** new core intents.

**Deliverables:**
- Adapter protocol + reference adapters.
- Contract tests for every adapter.
- Performance report.
- Release notes and migration notes.
- Updated `AGENTS.md`, README, schema docs, skill docs.

**Exit criteria:**
- All waves' tests pass.
- Capability report accurately reflects missing adapters.
- Performance budgets met or documented.
- Docs cover library, CLI, MCP, skill, and adapters.
- Release candidate approved.

**Demo:** install an optional adapter, ask a locate/impact/runtime question, see capability status.

## 6. Cross-wave testing strategy

| Layer | What |
|---|---|
| Unit | Extractors, event detectors, code graph, planner, gate, cache |
| Integration | Fixture apps for RR/TanStack/Expo; event patterns; monorepo |
| Contract | Envelope schema; MCP tool output; adapter output |
| Golden | Existing `--journey` snapshots; query answers per intent |
| Evaluation | Calibration + held-out acceptance sets; precision@k |
| Performance | Cold/warm index, query latency, code graph, runtime crawl |
| Regression | No change to prior wave contracts without schema version bump |

## 7. Decision gates

| Gate | When | If it fails |
|---|---|---|
| Current behavior frozen | Wave 0 | Do not start Wave 1 |
| NitroStack Python SDK license/stability | Wave 4 | Use TypeScript NitroStack (Apache-2.0) + `rhumb serve` behind the same tool contract |
| Semble benchmark | Wave 3 | Keep native retrieval; do not add an adapter |
| TS resolver spike | Wave 6 | Ship local graph + multi-language adapters; defer full cross-file promise |
| Runtime adapter reliability | Wave 7 | Keep protocol + static fallback; runtime stays experimental |
| Package boundary | Wave 8 | Stay monorepo-only; publish later |

## 8. Documentation deliverables

- This roadmap (current vs target, waves).
- Detailed query/envelope plan.
- `schema/query-envelope.v1.json`.
- MCP tool reference and skill contract.
- Adapter protocol documentation.
- Migration notes for existing `--journey` users.
- Per-wave release notes.

## 9. Deferred / explicitly not v1

- Prose answers from Rhumb itself.
- General-purpose code RAG.
- Native multi-language call graph.
- Cross-package monorepo call/link resolution.
- Public HTTP service by default.
- Published `rhumb-mcp` package.
- Full source-text chunk search.
- Runtime analytics platform features.

## 10. Immediate next step

Start with **Wave 0**. Do not start Wave 1 until the current `--journey` behavior is locked by golden tests and the baseline performance numbers are recorded. Then proceed wave by wave, with the exit criteria above as the only definition of done.
