# Rhumb platform evolution — engineer summary

**Status:** planning summary
**Audience:** engineers joining the Rhumb work or building adjacent AI layers
**Scope:** what Rhumb is today, what it is becoming, the decisions made, the wave plan, and how other AI layers in the company can reuse it.

---

## 1. TL;DR

Rhumb started as a **static frontend journey mapper**: routes + navigation edges → inbound journey paths, grouped by end route, with explicit gaps.

It is becoming an **evidence-first application graph / codebase context engine**:

- a normalized graph of routes, journeys, analytics events, and JS/TS code dependencies
- a natural-language query layer with five intents: `funnel`, `locate`, `architecture`, `impact`, `runtime`
- one universal JSON envelope with structured answers, evidence, and capability status
- four surfaces: Python library, CLI, NitroStack MCP server, coding-agent skill
- optional adapters for semantic search, code graphs, runtime validation, and analytics
- **no LLM in the core**; the coding agent explains from evidence

The work ships in waves. Each wave adds a capability, tests it, and must pass its exit criteria before the next wave starts.

---

## 2. What Rhumb is today

### 2.1 Product

Rhumb is a Python 3.11+ library and CLI that builds **static user-journey graphs from frontend source**:

1. Detect frontend frameworks from `package.json` (monorepo-aware).
2. Extract routes from config ASTs, filesystem routes, or generated route trees.
3. Scan navigation (`Link`, `navigate`, `redirect`, nav config).
4. Enumerate concrete paths and group them by **end route**.
5. Report unresolved targets as **gaps** rather than guessing.

No app runtime. No browser. No LLM in the extract path.

### 2.2 Current capabilities

| Entity | Today |
|---|---|
| Framework detection | React Router, TanStack Router, Expo Router; detects Next, Remix, Angular, Vue Router, SvelteKit, Vite+React |
| Routes | URL path, component, source file/line, layout, confidence, source kind |
| Navigation edges | `link`, `navigate`, `nav_config`, `redirect`, `filesystem`, `anchor` |
| Journey paths | Ordered route steps from a start route; capped at depth 5 / 40 paths |
| End-route map | `ends`: destination → inbound paths |
| Gaps | Unresolved targets, parse misses, dynamic nav |
| Events | None — `--instrument` is a stub |
| Semantic query | None |
| Code graph | None beyond route/nav extraction |
| Runtime validation | None |
| MCP / skill | None |

### 2.3 Current interfaces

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

### 2.4 Current output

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

### 2.5 Current architecture

```text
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

### 2.6 Current verification

- 50 pytest tests.
- CI: `uv sync --group dev` + `uv run pytest -q`.
- Publish to PyPI on GitHub release.
- `examples/tanstack-kitchen-sink/` checked-in output.
- No lint/typecheck config committed.

### 2.7 Current limits

- One start route per `build_journeys` call; depth/path caps.
- `ends` only reflects that start.
- Dynamic navigation becomes a gap.
- Cross-package deep links are not resolved.
- Auth/permission branches are not modeled.
- No event extraction, semantic query, code graph, impact analysis, or runtime validation.
- No MCP server, agent skill, HTTP API, or persistent cache.
- Framework support: React Router, TanStack, Expo; Vue/SvelteKit stubs; Next/Remix/Angular detection only.

---

## 3. What Rhumb becomes

### 3.1 One-sentence target

**Rhumb becomes a deterministic, evidence-first graph engine that answers natural-language questions about how users reach events and routes, what depends on what, and what could not be resolved — usable from Python, the CLI, MCP, and a coding-agent skill.**

### 3.2 Target layers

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

### 3.3 Query intents

| Intent | Answer |
|---|---|
| `funnel` | What paths lead to this route or event? |
| `locate` | Where are the routes/events/files/symbols for this concept? |
| `architecture` | What calls/imports/renders what? |
| `impact` | What breaks if I change this symbol/file/route/event? |
| `runtime` | Which routes are reachable, orphaned, or dead ends? |

### 3.4 Surfaces

| Surface | Role |
|---|---|
| Python import | Source of truth for apps, tests, CI |
| CLI | Human/CI/agent entry point; JSON default, text optional |
| MCP | NitroStack Python server; stdio default, HTTP opt-in |
| Skill | Agent behavior contract: when to call Rhumb, how to cite evidence |

### 3.5 Non-goals

- Prose answers or explanations in the core.
- General-purpose code RAG or chat.
- Runtime analytics platform.
- Full multi-language call graph in v1 (JS/TS native; adapters for others).
- Cross-package monorepo call/link resolution in v1.
- Public HTTP service by default.
- Replacing PostHog, Sourcegraph, Potpie, or Semble.

---

## 4. Why the category changes

### 4.1 Before

**Product category:** developer tools → static analysis / route visualization.
**Service category:** developer productivity utility.
**Job:** “Show me the routes and journeys.”
**Buyer:** frontend engineer.

### 4.2 Now

**Product category:** developer infrastructure → code intelligence / codebase context.
**Service category:** AI developer tooling / platform engineering / agent infrastructure.
**Job:** “Answer any structural question about this app with evidence, and let agents use that answer.”
**Buyer:** platform/DevEx teams, AI coding teams, product engineering.

### 4.3 Positioning

> **“Rhumb is the evidence-first application graph that answers how users reach events and routes, what depends on what, and what could not be resolved — for humans and coding agents.”**

Shorter market phrase:

> **“The queryable map of how your app actually works.”**

### 4.4 What it is not

- **Not a product analytics platform.** PostHog/Amplitude own runtime funnels. Rhumb explains the static structure behind those funnels.
- **Not a general code search engine.** Semble/Sourcegraph own “find code by text or meaning.” Rhumb answers graph questions and uses retrieval as a means.
- **Not an LLM code assistant.** Potpie/Cursor/Copilot generate explanations and changes. Rhumb produces deterministic evidence; the agent explains it.
- **Not an APM or runtime monitoring tool.** Playwright validation is optional, not the core.
- **Not a route visualizer.** nextmap/nav-map own the visual map. Rhumb owns the queryable graph and evidence.

---

## 5. Competitive landscape (open source and adjacent)

No single open-source project combines static route/nav extraction, analytics event extraction, event→route linking, natural-language query, and journey attachment. The space is split into adjacent categories.

| Category | Closest projects | Overlap |
|---|---|---|
| Static route/nav graphs | nextmap, nav-map, ReactGraph, AppGraph, Code.Voyage, Screen Map | Routes, layouts, navigation, architecture visualization |
| Route graph + analytics | TrueClara (commercial) | Static route graph scoped to runtime analytics |
| Analytics event extraction | @flisk/analyze-tracking, Segment Typewriter, Ordaze (commercial) | Track calls, custom wrappers, tracking schemas |
| Semantic code search | Semble, SeaGOAT | Natural-language code retrieval; Semble uses model2vec + BM25 + RRF |
| Code graph + Q&A | code-graph-rag, Potpie, StakGraph | Tree-sitter graphs, semantic search, LLM Q&A |
| Runtime analytics funnels | PostHog, Amplitude, Mixpanel | Runtime events/funnels, not static source |

**Differentiation:** the defensible core is the **normalized journey/event/code graph + event→route linking + evidence + capability orchestration**. Not semantic search alone, not analytics alone, not LLM Q&A alone.

**Strategic warning:** Semble already owns fast local semantic code search with the same model2vec + BM25 + RRF design. Rhumb should not position as “code search.” It should position as the graph/evidence layer that answers journey, event, impact, and reachability questions.

---

## 6. Core design decisions

| Decision | Choice |
|---|---|
| Ownership | Rhumb owns the journey/event graph + query contract; OSS engines are adapters |
| v1 intents | Funnel, locate, architecture, impact, runtime |
| v1 surfaces | Python library, CLI, MCP, agent skill |
| Native code graph | JS/TS/JSX/TSX full cross-file calls |
| Other languages | Optional StakGraph / code-graph-rag adapters |
| Resolution | Tree-sitter + TypeScript language service; heuristic fallback |
| Runtime | Native Playwright adapter, opt-in |
| MCP framework | NitroStack Python SDK primary; TypeScript fallback if license/stability blocks |
| MCP packaging | Monorepo only in v1; no separate PyPI release |
| MCP transport | stdio default; HTTP opt-in with auth |
| Skill delivery | Ship an installer |
| LLM boundary | None in core; agent-only explanation |
| Envelope | One universal structure with `intent`, `answer`, `results`, `capabilities`, `evidence` |

---

## 7. Target architecture

### 7.1 Capability platform

```text
Query
  ↓
Intent classifier              rules + exemplar embeddings
  ↓
Capability planner             required + optional capabilities
  ↓
Adapters
  ├─ journey_graph             native
  ├─ event_graph               native
  ├─ code_graph                native JS/TS + TS resolver
  ├─ semantic_search           native model2vec or Semble adapter
  ├─ runtime_validation        Playwright adapter, opt-in
  ├─ analytics_runtime         PostHog adapter, opt-in
  └─ external_graph            StakGraph/code-graph-rag, opt-in
  ↓
Evidence merge                 RRF + dedupe + provenance
  ↓
Answer assembly                funnel | locate | architecture | impact | runtime | mixed
  ↓
Universal envelope + capability report
```

### 7.2 Capability protocol

```python
class Capability(Protocol):
    id: str
    intents: frozenset[str]

    def available(self, ctx: QueryContext) -> CapabilityAvailability: ...
    def query(self, req: CapabilityRequest, ctx: QueryContext) -> CapabilityResult: ...
```

```python
@dataclass
class CapabilityResult:
    documents: list[Document]
    evidence: list[Evidence]
    cost_ms: int
    confidence: float
    truncated: bool
    status: "used" | "skipped" | "unavailable" | "failed"
```

Missing capability is not a negative answer. It is an explicit `unavailable`.

### 7.3 Code graph

Native JS/TS graph:

- Parse with tree-sitter.
- Resolve modules: relative imports, `/index`, `tsconfig` paths, barrels, workspace packages (best-effort).
- Resolve symbols: local, default/named/namespace/aliased, re-exports.
- Use TypeScript language service via Node for exact cross-file resolution.
- Fallback to heuristics with `inferred` confidence.
- Edges: `imports`, `defines`, `calls`, `renders`, `captures`, `links_to`, `handles`.
- Query: callers/callees, paths, cycles, hubs, reverse reachability, impact.
- Cache by file content hash; incremental updates.

Other languages come through adapters, not native resolvers, in v1.

### 7.4 Runtime adapter

- Native Playwright Python adapter behind `--runtime`.
- `--url http://localhost:3000`.
- Visit static routes; collect links, redirects, 404s, console errors, final URLs.
- Compare static edges vs runtime edges: orphans, dead ends, unreachable routes.
- Return `runtime_state` results.
- If not enabled: static reachability only, `runtime_validation: unavailable`.
- Never launch a browser for a normal static query.

---

## 8. Universal output envelope

One envelope for every query. `kind` is the discriminator; `data` carries kind-specific fields.

```json
{
  "schema_version": "1",
  "mode": "query",
  "query": "my activation event is user paying",
  "intent": "funnel",
  "intent_confidence": 0.87,
  "backend": "model2vec+lexical",
  "model": {
    "name": "minishlab/potion-code-16M-v2",
    "revision": "<hf-commit>",
    "model2vec": "0.10.0"
  },
  "filters": {
    "kinds": ["event", "route"],
    "top_k": 5,
    "per_kind": false,
    "min_relevance": { "event": 0.32, "route": 0.35 },
    "scope": "all_entries"
  },
  "answer": {
    "kind": "funnel",
    "subject": { "kind": "event", "name": "payment_completed" },
    "paths": [["/", "/cart", "/checkout"]],
    "confidence": "high"
  },
  "capabilities": [
    { "id": "journey_graph", "required": true, "status": "used", "elapsed_ms": 3 },
    { "id": "event_graph", "required": true, "status": "used", "elapsed_ms": 2 },
    { "id": "semantic_search", "required": false, "status": "used", "elapsed_ms": 11 },
    { "id": "runtime_validation", "required": false, "status": "unavailable", "reason": "not enabled" }
  ],
  "projects": [
    { "framework": "react-router", "root": "apps/web", "entries_considered": 4, "truncated": false }
  ],
  "counts": { "event": 1, "route": 1 },
  "results": [
    {
      "kind": "event",
      "id": "event:apps/web:payment_completed:src/pages/Checkout.tsx:42",
      "title": "payment_completed",
      "project_root": "apps/web",
      "framework": "react-router",
      "score": 0.91,
      "relevance": 0.42,
      "data": {
        "name": "payment_completed",
        "callee": "posthog.capture",
        "source_file": "src/pages/Checkout.tsx",
        "source_line": 42,
        "linked_routes": ["/checkout"],
        "link_method": "page_file",
        "link_confidence": "high",
        "funnels": { "/checkout": [["/", "/cart", "/checkout"]] }
      },
      "evidence": [
        {
          "source_file": "src/pages/Checkout.tsx",
          "source_line": 42,
          "analyzer": "event_graph",
          "method": "posthog.capture",
          "confidence": "high"
        }
      ]
    }
  ],
  "unresolved": [],
  "gaps": []
}
```

Stability rules:

- Results sort by `score` desc, then `kind`, `title`, `id`.
- Timings and cache status are stderr only; not in JSON.
- Empty `results` means nothing passed the relevance gate, not that the query failed.
- `capabilities` must accurately report `used`, `skipped`, `unavailable`, or `failed`.

---

## 9. NitroStack MCP server

### 9.1 Choice

- **NitroStack Python SDK primary** (`nitrostack` on PyPI, Python 3.10+).
- Direct `from rhumb.query import ...` — no shell/HTTP bridge.
- NitroStack TypeScript (Apache-2.0) is the fallback if the Python SDK license/stability blocks shipping.
- Both implement the same tool contract.

### 9.2 Project shape

```text
mcp-server/
├── main.py
├── app_module.py
├── modules/
│   ├── query/
│   ├── funnel/
│   ├── locate/
│   ├── impact/
│   ├── runtime/
│   └── graph/
├── health/
├── skills/
│   └── rhumb/SKILL.md
├── tests/
├── pyproject.toml
├── uv.toml
├── .python-version
└── .env.example
```

### 9.3 NitroStack CLI workflow

NitroStack CLI is the Angular-CLI equivalent:

| Angular CLI | NitroStack CLI |
|---|---|
| `ng new` | `nitrostack-py init rhumb-mcp --template python-starter` |
| `ng generate module` | `nitrostack-py generate module query` |
| `ng generate service` | `nitrostack-py generate service rhumb` |
| `ng generate guard` | `nitrostack-py generate guard workspace` |
| `ng serve` | `nitrostack-py dev` |
| `ng build` | `nitrostack-py pack` |
| lint | `nitrostack-py validate` |

Use generators for all modules, tools, services, guards, pipes, interceptors, and filters. Check exact flags with `nitrostack-py generate --help`.

### 9.4 MCP tools

| Module | Tool | Rhumb call |
|---|---|---|
| `query` | `query` | `query_codebase` |
| `funnel` | `funnel` | `query_funnel` |
| `locate` | `locate` | `query_locate` |
| `impact` | `impact` | `query_impact` |
| `runtime` | `runtime` | `query_runtime` |
| `graph` | `graph` | `query_graph` |

Supporting:

- `@resource rhumb://projects`
- `@resource rhumb://schema/query-envelope`
- `@prompt rhumb_explain_funnel`
- `@prompt rhumb_review_impact`
- `RhumbService` — engine access, path policy, context/index cache
- `WorkspaceGuard` — restrict `path` to `RHUMB_ALLOWED_ROOTS`
- `LocalOnlyGuard` — stdio/local HTTP only
- `ApiKeyGuard` — required for HTTP transport
- `EnvelopeInterceptor` — validate tool outputs against the schema
- `RhumbErrorFilter` — map engine errors to MCP errors
- Health checks for engine/model/cache/runtime

### 9.5 Skill installer

`rhumb-mcp install --agent opencode|cursor|claude|codex [--global|--project]`

Writes:

- skill file, e.g. `~/.config/opencode/skills/rhumb/SKILL.md`
- `/rhumb` command where supported
- MCP server config through the agent’s native mechanism where possible
- backup before overwriting

Skill rules:

1. Prefer `query` for ambiguous questions.
2. Use `funnel`/`impact`/`locate`/`runtime` when the target is known.
3. Read `answer`, `results[].data`, `results[].evidence`, `capabilities`.
4. Cite `source_file:source_line`.
5. Say “not found” when `results` is empty.
6. Say “runtime unavailable” when the capability was skipped.
7. Never invent routes, events, paths, or call edges.

---

## 10. Wave plan

Rules for every wave:

1. Previous wave's exit criteria must pass.
2. The wave is independently demonstrable.
3. Every capability reports status.
4. No prior contract changes without a schema version bump.
5. Tests and docs ship with the wave.
6. If a wave exceeds budget, cut scope, not correctness.

| Wave | Capability | Exit criteria |
|---|---|---|
| **0** | Baseline + contract freeze | Existing `--journey` output locked by golden tests; baseline performance recorded |
| **1** | Funnel from route + universal envelope | Route funnels work on all three frameworks; schema validates; existing API unchanged |
| **2** | Event graph + activation funnels | PostHog/Segment/Firebase/custom events → routes with evidence; dynamic names unresolved |
| **3** | Semantic locate + natural-language targets | “user paying” resolves; golden precision thresholds pass; no-match explicit |
| **4** | NitroStack MCP + skill installer | MCP tools work over stdio; skill installer works; NitroStack license gate passed |
| **5** | Code graph: symbols/imports/local calls | Architecture + local impact with labeled confidence |
| **6** | Full cross-file call graph + TS resolver | Path alias/barrel/cross-file impact pass spike; fallback explicit |
| **7** | Runtime Playwright adapter | Reachability/orphan/dead-end answers on fixture; static fallback |
| **8** | Adapters + hardening + release | Contract tests, performance budgets, docs, release candidate |

### Wave details

**Wave 0 — Baseline**
- Golden snapshots for `--journey` on RR/TanStack/Expo.
- Regression tests for `ends`, `gaps`, monorepo detection.
- Baseline timings.
- No user-facing changes.

**Wave 1 — Funnel from route**
- Universal envelope + `query_funnel`.
- CLI `--query` / `--intent funnel --target`.
- `default` / `from` / `all_entries` scopes.
- Evidence rows.
- No events, vectors, code graph, MCP, runtime.

**Wave 2 — Events**
- Event extraction with import bindings, aliases, constants, barrels.
- Event→route linking by page/layout/component.
- Activation funnels with exact/lexical targets.
- Dynamic names → `unresolved`.

**Wave 3 — Semantic**
- model2vec + BM25 + RRF.
- Per-kind absolute relevance gate, calibrated on held-out set.
- `locate` intent + natural-language funnel targets.
- Golden evaluation; Semble benchmark.

**Wave 4 — MCP + skill**
- NitroStack Python project.
- `query`, `funnel`, `locate` tools.
- Resources, prompts, guards, health, stdio, installer.
- Schema contract tests.

**Wave 5 — Code graph local**
- Symbols, imports, route→component, event→source, local call edges.
- `architecture` + local `impact`.
- MCP `impact`/`graph` behind a flag.

**Wave 6 — Cross-file graph**
- TypeScript resolver, path aliases, barrels, aliased imports.
- Cross-file calls and impact chains.
- Node-missing fallback.
- If accuracy fails, narrow to local graph + adapters.

**Wave 7 — Runtime**
- Playwright adapter, opt-in.
- Orphans, dead ends, unreachable routes.
- MCP `runtime` tool.
- Loopback-only default.

**Wave 8 — Adapters + release**
- Semble, StakGraph, code-graph-rag, PostHog, flisk adapters.
- Capability registry + contract tests.
- Performance hardening, docs, release checklist.
- Decision on publishing `rhumb-mcp` later.

---

## 11. How other AI layers in the company can reuse this

Rhumb should not remain a single-product tool. The reusable assets are the **contract**, the **graph**, the **capability pattern**, and the **agent surface**.

### 11.1 Reuse layer model

```text
Other AI layers / agents
  ├─ engineering agent
  ├─ QA / release agent
  ├─ product analytics agent
  ├─ docs / onboarding agent
  ├─ platform / DevEx agent
  └─ support / operations agent
        │
        ├─ MCP tools (stdio/HTTP)
        ├─ Python library
        ├─ CLI JSON
        └─ shared envelope schema
                │
        Rhumb capability platform
          journey + event + code graph + adapters
```

### 11.2 What to reuse

| Asset | Reuse |
|---|---|
| **Universal envelope** | Any AI layer can consume `answer`, `results`, `evidence`, `capabilities` without learning Rhumb internals |
| **Capability protocol** | Other domains can add adapters (tickets, orders, docs, infra) behind the same planner |
| **Evidence model** | Every AI answer can cite file/line, analyzer, method, confidence |
| **Capability status** | Agents can distinguish “no answer” from “capability unavailable” |
| **MCP server pattern** | NitroStack Python project + guards + schema validation + stdio default |
| **Skill pattern** | Agent behavior contract with citation and no-invention rules |
| **Evaluation harness** | Golden queries per intent, precision@k, negative queries, contract tests |
| **Graph engine** | Journey/event/code graph can feed multiple agents, not just one query mode |

### 11.3 Concrete reuse by AI layer

| AI layer | How it uses Rhumb |
|---|---|
| **Engineering / coding agent** | `impact` before edits, `locate` to find code, `funnel` to understand user flows, `architecture` to trace calls |
| **QA / release agent** | `runtime` to find orphans/dead ends; `impact` to scope regression tests; `funnel` to derive critical paths |
| **Product analytics agent** | `funnel` to map activation flows; `locate` to find event call sites; coverage between events and routes |
| **Docs / onboarding agent** | `funnel` + `locate` to generate route maps, flow docs, and onboarding guides with citations |
| **Platform / DevEx agent** | `architecture` + `impact` for dependency risk, ownership, migration planning |
| **Support / operations agent** | Use the same envelope/capability pattern for ticket/order/infra graphs; Rhumb's code graph is one adapter source |

### 11.4 Integration contracts

Other AI layers should integrate through one of these, in order of preference:

1. **MCP tools** — `query`, `funnel`, `locate`, `impact`, `runtime`, `graph`.
2. **Python library** — `query_codebase`, `query_funnel`, `query_locate`, `query_impact`, `query_runtime`, `query_graph`.
3. **CLI JSON** — `rhumb <path> --query ... --format json`.
4. **HTTP** — opt-in local service for non-Python or remote tools.
5. **Shared schema** — `schema/query-envelope.v1.json` for validation and codegen.

Do not couple other AI layers to Rhumb's internal modules. Use the envelope and tool contract.

### 11.5 Reusable architecture pattern (domain-agnostic)

The pattern is not code-specific:

```text
natural-language query
  → intent classifier
  → capability planner
  → domain adapters
  → evidence merge
  → structured answer
  → capability report
```

Other teams can reuse this for:

- support: ticket/order/customer graph
- ops: service/deployment/incident graph
- finance: invoice/payment/ledger graph
- docs: document/section/owner graph

The invariant is: **deterministic evidence first, LLM explanation second.**

### 11.6 Governance and security reuse

- **Read-only by default.** Query tools do not mutate the codebase.
- **Workspace allowlist.** `RHUMB_ALLOWED_ROOTS` prevents arbitrary path reads.
- **Local-first.** stdio default; HTTP opt-in with API key and localhost binding.
- **Evidence citations.** Agents must cite `source_file:source_line`.
- **No-invention rule.** Empty results must be reported as empty.
- **Capability transparency.** Agents must surface `unavailable`/`skipped` capabilities.
- **Schema validation.** Tool outputs are validated before reaching agents.
- **License audit.** Adapters and NitroStack SDK must be permissively licensed before shipping.

---

## 12. Risks and open decisions

| Risk / decision | Mitigation |
|---|---|
| NitroStack Python SDK license/stability | Wave 4 gate; TypeScript NitroStack (Apache-2.0) fallback behind same contract |
| Full cross-file call graph is hard | Wave 6 spike; hybrid TS resolver; fallback to local graph + adapters |
| Semble already owns semantic code search | Benchmark in Wave 3; integrate or keep native; position on graph/evidence, not search |
| Scope explosion | Waves with exit criteria; capability status; cut scope not correctness |
| MCP tool/schema drift | Shared `schema/query-envelope.v1.json`; contract tests |
| Runtime adapter flakiness | Opt-in; static fallback; loopback-only |
| Adapter dependency sprawl | Capability protocol; pinned versions; license audit; contract tests |
| Agent invents routes/events | Skill contract + evidence-first envelope + empty-result rules |
| Monorepo-only MCP adoption | Document source install; publish `rhumb-mcp` after v1 stabilizes |

---

## 13. Glossary

| Term | Meaning |
|---|---|
| **Journey graph** | Routes, nav edges, journey paths, gaps |
| **Event graph** | Analytics event call sites, names, source locations, linked routes |
| **Code graph** | Symbols, imports, calls, renders, route/component/event links |
| **Funnel** | Inbound paths ending at a route or event |
| **Intent** | `funnel`, `locate`, `architecture`, `impact`, `runtime` |
| **Capability** | A pluggable engine that answers part of an intent |
| **Evidence** | File/line, analyzer, method, confidence for a result |
| **Envelope** | The one JSON structure returned by every query |
| **Gap** | Something Rhumb could not resolve; never silently guessed |
| **Adapter** | Optional integration for an external engine (Semble, StakGraph, PostHog, etc.) |

---

## 14. Session artifacts

Planning artifacts produced during this conversation:

- [`rhumb-platform-plan.md`](./rhumb-platform-plan.md) — current state, target, wave plan.
- [`rhumb-semantic-query-plan.md`](./rhumb-semantic-query-plan.md) — detailed query/envelope design.
- Repository `AGENTS.md` — repo commands, layout, invariants, tests.
- OpenCode chopchop skill installed and configured for plan critique.

This summary is the engineer-facing overview. The plan files are the detailed working documents.

---

## 15. Immediate next step

Start with **Wave 0**, not feature work:

1. Freeze current `--journey` behavior with golden tests.
2. Record baseline extraction timings.
3. Confirm the NitroStack Python SDK license/stability gate before Wave 4.
4. Run the TypeScript resolver spike before Wave 6.

Do not start Wave 1 until Wave 0 passes. Do not start a wave until the previous wave's exit criteria pass.
