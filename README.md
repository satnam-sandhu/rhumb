![Rhumb logo](assets/icon-readme.png)

# Rhumb

> Constant-bearing journeys through your app.

Static **user journey** graphs from frontend source and **HTTP endpoint** graphs from Python backends — routes, navigation edges, concrete paths, and framework-composed API paths. No runtime. No LLM in the extract path.

[![PyPI version](https://img.shields.io/pypi/v/rhumb.svg)](https://pypi.org/project/rhumb/)
[![Python versions](https://img.shields.io/pypi/pyversions/rhumb.svg)](https://pypi.org/project/rhumb/)
[![MIT license](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

---

## Contents

- [Overview](#overview)
  - [Live sample](#live-sample)
  - [Token economics (measured)](#token-economics-measured)
- [Framework support](#framework-support)
- [Prerequisites](#prerequisites)
- [Install](#install)
  - [Develop from clone](#develop-from-clone)
- [CLI](#cli)
  - [Agent bundle (`rhumb.agent.v1`)](#agent-bundle-rhumbagentv1)
  - [Query mode (routes, events, and locate)](#query-mode-routes-events-and-locate)
  - [Backend endpoints (Python)](#backend-endpoints-python)
- [Library (programmatic)](#library-programmatic)
- [Output format](#output-format)
  - [CLI sample session](#cli-sample-session)
- [What it cannot do (gaps & limits)](#what-it-cannot-do-gaps--limits)
- [Core types](#core-types)
- [How it works](#how-it-works)
- [License](#license)

---

## Overview

### Live sample

Ran on the public [TanStack Router kitchen-sink](https://github.com/TanStack/router/tree/main/examples/react/kitchen-sink-file-based) example:

![rhumb CLI on TanStack kitchen-sink](examples/tanstack-kitchen-sink/demo.gif)

Checked-in output: [`examples/tanstack-kitchen-sink/journeys.json`](examples/tanstack-kitchen-sink/journeys.json) (`ends` + real `gaps` from dynamic nav). How to reproduce: [examples/tanstack-kitchen-sink/README.md](examples/tanstack-kitchen-sink/README.md).

### Token economics (measured)

An agent asked to instrument a known activation moment ("when a user starts a
Product Health investigation") first has to find the code that owns it. Same
task, same model (`claude-sonnet-5-5`), same prompt, 3 runs per cell, on a
production TanStack Router app — 43 routes, 457 files under `src/`. All runs
answered correctly, so this is cost, not an accuracy trade-off.

Total tokens = every prompt token billed + output. Cost at $2 / $10 per Mtok:

| Task, in product words | grep / read | Graphify | Rhumb |
|---|---:|---:|---:|
| Product Health investigation started | 14,157 | 19,547 | **6,698** |
| Aha page | 18,682 | 13,398 | **8,687** |
| Start Activation button | 40,861 | 28,515 | **23,825** |
| Negative control ("kubernetes deployment") | 11,437 | 27,225 | **8,333** |
| **All four** | **85,137 / $0.204** | **88,685 / $0.202** | **47,543 / $0.118** |

Rhumb uses **44% fewer tokens and is 42% cheaper** than a grep/read agent loop,
and **46% fewer / 42% cheaper** than Graphify. Per correct answer the gap widens
to **51–55% fewer** tokens, because it does not spend budget flailing.

When both graph tools return the correct file, the answer payload itself is the
cleanest comparison — same correctness, different result size:

| Task | Graphify result (rank) | Rhumb result (rank) | Rhumb advantage |
|---|---:|---:|---:|
| Product Health investigation started | 1,668 (#1) | **347 (#1)** | 4.8× smaller |
| Aha page | 1,647 (#1) | **324 (#1)** | 5.1× smaller |
| Start Activation button | 1,646 (#3) | **321 (#1)** | 5.1× smaller |

The raw grep hit set is larger still — 1 K–190 K tokens across these tasks — but
that is a file list to read, not a ranked answer. The end-to-end saving is 44%,
not 99%, because a careful agent still spends most of its tokens verifying the
edit site; both numbers are in the method doc.

Method, caveats (including where these tasks flatter Rhumb), the harness, and the
rules for quoting these numbers: [`docs/token-economics.md`](docs/token-economics.md).
Reproduce with [`bench/token_economics/`](bench/token_economics/).

---

## Framework support

| Framework | Status | Dynamic route resolution | Notes |
|-----------|--------|---------------------------|-------|
| React Router | **Supported** | Coming soon | Config / JSX routes + Link / navigate / redirect |
| TanStack Router | **Supported** | ✅ | FS + `routeTree.gen.ts` + virtual routes + nav |
| Expo Router | **Supported** | Coming soon | Filesystem `app/` + Link / `router.*` |
| Vue Router | **Supported** | Coming soon | Router TS/JS config + `.vue` RouterLink / router.push |
| SvelteKit | **Supported** | Coming soon | `src/routes` + `+page` / `+layout` + Svelte markup/goto/redirect |
| Next.js | **Supported** | Coming soon | `app/` / `pages/` filesystem + Link / router / redirects |
| Remix | **Supported** | Coming soon | `app/routes` file conventions + Link / navigate / redirects |
| Angular | **Supported** | Coming soon | TS `Routes` arrays + templates / router.navigate |
| Vite + React (no router) | Detected, skipped | — | No router graph; projects using React Router are detected as React Router instead |

Every **Supported** row has a registered journey extractor and is detected from
`package.json` (with monorepo package roots). Vite + React without a router is
recognized but intentionally skipped until there is a route graph to extract.

**Dynamic route resolution** statically follows route constants, finite route
tables, path helpers, templates, and redirect guards into the known route tree.
Ambiguous or runtime-only targets remain explicit gaps. It is available for
TanStack Router today, with other extractors coming soon.

Backend endpoints are a separate mode (`--endpoints`), not a journey plugin:

| Backend | Status | Notes |
|---------|--------|-------|
| FastAPI | **Supported** | Decorators, `APIRouter(prefix=)`, `include_router` |
| Flask | **Supported** | `@route`/verb decorators, `Blueprint(url_prefix=)`, `register_blueprint` |
| Django | **Supported** | `urlpatterns`, `path`/`re_path`, `include()` trees, `ROOT_URLCONF` |
| DRF routers | Reported as a gap | `include(router.urls)` is not expanded |
| Litestar | Coming soon | `@get`/`@route` handlers, `Router(path=)` |
| Sanic | Coming soon | `@app.get`, `Blueprint(url_prefix=)` |
| Quart | Coming soon | Flask-compatible async API — same engine as Flask |
| Starlette | Coming soon | `Route` / `Mount` tables (also appears under FastAPI) |
| Falcon | Coming soon | `add_route` + resource classes |
| Pyramid | Coming soon | `add_route` / `add_view` config scan |
| Tornado | Coming soon | `Application([(pattern, Handler)])` |
| Django Ninja | Coming soon | `NinjaAPI`, `Router`, decorators |
| Bottle | Coming soon | `@route` decorators (single-file apps) |
| Express / Fastify / NestJS | Exploratory | Node/TS — would reuse the existing tree-sitter JS parser |
| Gin / Echo / Fiber | Exploratory | Go — needs a new language frontend |
| Rails | Exploratory | Ruby — needs a new language frontend |
| Spring Boot | Exploratory | Java/Kotlin — needs a new language frontend |
| ASP.NET | Exploratory | C# — needs a new language frontend |
| Laravel | Exploratory | PHP — needs a new language frontend |

Detection currently recognizes only the three **Supported** Python rows; `--endpoints`
parses Python only, so the **Exploratory** rows need a new language frontend and are
not scheduled. The Python rows reuse the same `ast` router engine, so they are
additive rather than a rethink.

---

## Prerequisites

| Tool | Version | Why |
|------|---------|-----|
| [Python](https://www.python.org/downloads/) | **3.11+** | Runtime (`requires-python = ">=3.11"`) |
| [Git](https://git-scm.com/) | any recent | Clone for local development |
| [uv](https://docs.astral.sh/uv/) | latest | Recommended — sync deps + run CLI without a global `pip install` |

Optional: Node.js only if you later use the TypeScript binder miss-path against a project that needs it; the default tree-sitter path does not require Node.

Install uv (if needed):

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

---

## Install

```bash
pip install rhumb
# or
uv add rhumb
```

Then:

```bash
rhumb ./my-app --journey
```

```python
from rhumb import extract_end_routes
print(extract_end_routes("./my-app"))
```

Pre-release / from git:

```bash
uv pip install git+https://github.com/satnam-sandhu/rhumb.git
# or
pip install git+https://github.com/satnam-sandhu/rhumb.git
```

### Develop from clone

```bash
git clone https://github.com/satnam-sandhu/rhumb.git
cd rhumb
uv sync --group dev          # creates .venv + installs deps
uv run rhumb ./path/to/my-app --journey
uv run pytest -q
```

---

## CLI

```bash
# Journey JSON on stdout (pipe-friendly) — includes ends + gaps
rhumb ./my-app --journey

# Same JSON + end-grouped journeys / routes / edges / gaps on stderr
rhumb ./my-app --journey --verbose

# Write to a file
rhumb ./my-app --journey > journeys.json

# PostHog instrumentation (stub)
rhumb ./my-app --instrument

# Python backend endpoints (FastAPI / Flask / Django)
rhumb ./backend --endpoints

# Agent bundle (rhumb.agent.v1): mappings + chunks + local pinned embeddings
rhumb ./my-app --agent-bundle ./out/bundle
```

Stdout is only the JSON envelope when you use `--journey` (verbose detail goes to stderr).

### Agent bundle (`rhumb.agent.v1`)

```bash
# Atomic bundle: manifest.json + routes/journeys/mappings/chunks/embeddings JSONL
rhumb ./my-app --agent-bundle ./out/bundle

# Override deterministic caps for very large repos
rhumb ./my-app --agent-bundle ./out/bundle --max-files 10000 --max-chunks 30000
```

`--agent-bundle` writes the six files atomically, validates them before publishing,
and prints `manifest.json` on success. Embeddings use Rhumb's pinned local model
(256-d, no provider flags or credentials); chunks are token-bounded to the
model's context. See [`docs/agent-bundle.md`](docs/agent-bundle.md) for the
contract, chunker, security exclusions, and consumer notes (including
query-time model consistency).

Tested on large open-source apps including `cal.com`, `formbricks`, `novu`,
`documenso`, and `supabase`. Findings fixed during that audit and remaining
known gaps (React Router v7 file routes, unregistered Vite apps, wrapper-based
analytics/flags, dynamic route expressions, default caps on huge repos) are
tracked in [`docs/agent-bundle-findings.md`](docs/agent-bundle-findings.md).

### Query mode (routes, events, and locate)

```bash
# Fetch the pinned embedding model once (~33 MB). Semantic retrieval is part of
# the base install and runs by default; this only does the download. Add a path
# to also build that project's document vectors, so the first query is a cache hit.
rhumb --warmup
rhumb ./my-app --warmup

# What leads to this route?
rhumb ./my-app --query "what leads to /checkout?"

# Same question, human-readable
rhumb ./my-app --query "what leads to /checkout?" --format text

# Skip the text parser
rhumb ./my-app --target /checkout

# What leads to this analytics event?
rhumb ./my-app --event payment_completed
rhumb ./my-app --query "what leads to payment_completed?"

# Custom analytics wrapper
rhumb ./my-app --query "paying" --event-call trackEvent --event-call analytics.track

# Only count paths that start at a known route
rhumb ./my-app --target /checkout --scope from --from /cart

# CI: fail when there is no funnel
rhumb ./my-app --query "what leads to /nonexistent" --fail-on-empty   # exit 3

# Where is this concept? (Wave 3 locate: routes, events, files, gaps, framework)
rhumb ./my-app --query "where is auth handled?"
rhumb ./my-app --query "chekout" --kind route --top-k 3
rhumb ./my-app --query "where is analytics" --kind file

# A vague funnel target resolves without an LLM
rhumb ./my-app --query "my activation event is user paying"
```

Every query returns one envelope (`schema_version: "1"`) with
`intent`, `answer`, `results[].data.funnels`, per-hop `evidence`, `capabilities`,
`unresolved`, and `gaps`. `--format text` is a view over that same envelope.

Event results carry every call site, every linked route (with the method that
produced the link), and the same funnel paths a route result uses:

```json
{
  "kind": "event",
  "id": "event:.:payment_completed",
  "data": {
    "name": "payment_completed",
    "callee": "posthog.capture",
    "call_sites": [{ "source_file": "src/pages/Checkout.tsx", "source_line": 7, "detector": "posthog" }],
    "links": [{ "route": "/checkout", "method": "page_file", "confidence": "high" }],
    "funnels": { "/checkout": [{ "steps": ["/", "/cart", "/checkout"] }] }
  }
}
```

Supported detectors: PostHog, Segment, Firebase, plus repeatable `--event-call`.
Names are resolved statically — literals, template strings, same-file constants,
object properties, imported constants, and one-hop barrel re-exports (max two
hops). Anything else is reported as `event_dynamic_name`; it is never guessed.

Four rules worth knowing:

- **Absence is labelled.** `no_path_in_graph` means the search was complete;
  `enumeration_truncated`, `entries_truncated`, and `no_path_within_max_depth`
  mean it was not. The CLI never says "unreachable" when the search was bounded.
  Events use the same discipline: `event_not_found` only when the event scan was
  complete, otherwise `event_not_found_incomplete`.
- **Unlinked is not unreachable.** `event_unlinked` means no route explains the
  capture, so journeys were not computed — it is never paired with a `no_path_*`
  claim.
- **Links carry method and confidence.** `page_file`, `layout`, or
  `component_stem`; a shared layout links to every route that uses it.
- **Caps are per project.** `--top-k` limits what is shown; `paths_available`
  reports how many were found. Neither silently drops an answer.

Wave 3 adds local retrieval: char n-gram TF-IDF, plus pinned `model2vec` vectors
that ship with the package and run by default. Results pass a **per-kind absolute
relevance gate**; fusion only decides order. There is no LLM and no hosted
inference. The only network access is the one-time model download, which
`rhumb --warmup` does explicitly (or let the first `--query` fetch it). If the
weights are absent, retrieval falls back to lexical and says so on stderr; pass
`--require-vectors` to make that an error, or `--no-vectors` to skip the model
entirely.

- **No forced top-1.** A miss returns `results: []` plus `no_results`, or
  `no_results_incomplete` when vectors, the event scan, or the document index
  was incomplete. `semantic_search_limited` says the fallback was lexical-only.
- **Route tokens are terminal.** `what leads to /chekout?` is
  `target_not_found`, not a semantic guess. Retrieval is for free text.
- **Ambiguity is listed, not collapsed.** `ambiguous_target` carries every gated
  candidate; narrow it with `--kind`, `--event`, or `--target`.
- **Target resolution is auditable.** A retrieval-resolved funnel carries
  `answer.target_resolution` and per-result `data.match` ranks.
- **Calibrated, not tuned at query time.** Thresholds live in
  `src/rhumb/query/index.py`; `scripts/calibrate_relevance.py` recalibrates the
  calibration set only, and `RHUMB_RUN_EVAL=1 uv run pytest -m eval -q` runs the
  separate acceptance set. The current sample is small, so thresholds are marked
  provisional in `docs/wave-3-eval.md`.

`--intent architecture|impact|runtime` still returns an envelope that reports the
missing capability instead of guessing. The contract and its deliberate
deviations from the planning docs live in
[`src/rhumb/query/schema/README.md`](./src/rhumb/query/schema/README.md).

### Backend endpoints (Python)

Static extraction for Python HTTP backends. Nothing is installed, imported, or
executed — only `ast` parses the source.

```bash
rhumb ./backend --endpoints
```

```json
{
  "projects": [{
    "framework": "fastapi",
    "root": ".",
    "endpoints": [{
      "methods": ["GET"],
      "path": "/api/users/{user_id}",
      "handler": "get_user",
      "framework": "fastapi",
      "source_file": "app/routes/users.py",
      "source_line": 8,
      "confidence": "high"
    }],
    "gaps": []
  }]
}
```

Detection reads `pyproject.toml`, `requirements*.txt`, `Pipfile`, `setup.py`, and
`setup.cfg` (falling back to an import scan). Router/blueprint prefixes and
include/`register_blueprint` mount prefixes are composed into one path, and path
parameters are normalized across frameworks: `<int:pk>`, `{pk}`, and
`(?P<pk>[0-9]+)` all become `/{pk}`.

- **Gap-first.** Non-literal paths, unresolved `include(...)`, unmounted routers,
  and unparseable files become `gaps`, never guessed paths. An unmounted router
  is emitted under its local prefix at `medium` confidence, with a gap that says
  so.
- **Django has no verbs at the URL layer**, so `methods` is `[]` and the handler
  is named (`views.detail`). `re_path` is `medium` confidence. DRF
  `include(router.urls)` is a gap.
- `.py` files never enter `--journey` or `--query`; frontend behavior is
  unchanged.

---

## Library (programmatic)

### Preferred: ends + gaps envelope

`extract_end_routes` returns a **JSON-serializable `dict`** (not a string). Same shape as the CLI.

```python
from rhumb import extract_end_routes
import json

result = extract_end_routes("./my-app")

for project in result["projects"]:
    print(project["framework"], project["root"])
    for end_route, paths in project["ends"].items():
        print(end_route, len(paths))
    for gap in project["gaps"]:
        print("gap:", gap["message"])

# need a JSON string / HTTP body / file?
payload = json.dumps(result, indent=2)
json.dump(result, open("journeys.json", "w"), indent=2)
```

### Query: funnel from a route

```python
from rhumb import query_funnel, query_codebase

# Target already known
payload = query_funnel("./my-app", "/checkout")
answer = payload["answer"]          # {kind, subject, path_count, confidence, ...}
result = payload["results"][0]
for path in result["data"]["funnels"]["/checkout"]:
    print(" → ".join(path["steps"]), path["confidence"])
    for edge in path["edges"]:
        for evidence in edge["evidence"]:
            print("  ", evidence["source_file"], evidence["source_line"])

# Target parsed from text (rules only — no model)
payload = query_codebase("./my-app", "what leads to /checkout?")
```

### Query: locate

```python
from rhumb import query_locate

payload = query_locate(
    "./my-app",
    "where is auth handled?",
    kinds=["file", "route"],   # optional; default is every locate kind
    top_k=5,
    per_kind=False,
)
payload["answer"]                  # {kind: "locate", result_count, ...}
for result in payload["results"]:
    print(result["kind"], result["title"], result["score"], result["relevance"])
    print(result["data"].get("match"))   # lexical/vector ranks + RRF
```

### Query: funnel from an event

```python
from rhumb import query_funnel, query_codebase

# Target already known
payload = query_funnel("./my-app", event="payment_completed")
result = payload["results"][0]
result["data"]["name"]             # "payment_completed"
result["data"]["call_sites"]       # every capture site, with its detector
result["data"]["links"]            # [{route, method, confidence}, ...]
result["data"]["funnels"]          # {linked route: [path, ...]}

# Custom wrapper callees
payload = query_funnel("./my-app", event="paying", event_calls=("trackEvent",))

# Event name parsed from text ("user paying" is Wave 3, not a guess)
payload = query_codebase("./my-app", "what leads to payment_completed?")
```

An event can link to several routes (a layout, a shared component). Each linked
route gets its own funnel, and `answer.path_count` is the sum. `event_unlinked`
means no route explained the capture — Rhumb then does not claim anything about
paths.

`query_funnel` never prints and never raises for "no paths": absence is reported
in `answer.path_count == 0` plus a typed `unresolved` reason. It raises
`ValueError` only for invalid input (bad caps, unknown `--from`).

### Backend endpoints: extract

`extract_endpoints` returns the same JSON-serializable envelope as the CLI.

```python
from rhumb import extract_endpoints

payload = extract_endpoints("./backend")
for project in payload["projects"]:
    print(project["framework"], project["root"])
    for endpoint in project["endpoints"]:
        print(endpoint["methods"], endpoint["path"], "→", endpoint["handler"])
    for gap in project["gaps"]:
        print("gap:", gap["message"], gap["source_file"])
```

### Reuse detection across calls

```python
from rhumb import analyze, extract_end_routes

ctx = analyze("./my-app")   # detect frameworks once
result = extract_end_routes(ctx)
```

### Lower-level: full journey graphs

```python
from rhumb import extract_journeys

for graph in extract_journeys("./my-app"):
    print(graph.framework)       # e.g. "tanstack-router"
    print(len(graph.routes), "routes")
    print(len(graph.edges), "edges")
    print(len(graph.journeys), "journeys")
    for gap in graph.gaps:
        print("gap:", gap.message)
```

### Per-framework extractors

```python
from pathlib import Path
from rhumb import detect_all_frameworks, get_extractor

root = Path("./my-app")
for detection in detect_all_frameworks(root):
    extractor = get_extractor(detection.framework)
    if extractor is None:
        continue
    graph = extractor.extract(root, detection)
```

---

## Output format

Always one envelope (single app or monorepo):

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
        ],
        "/profile": [
          ["/", "/profile"]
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

| Field | Meaning |
|-------|---------|
| `ends` | End screen → all inbound journey paths that terminate there |
| `gaps` | What we could **not** resolve (same rows `-v` prints) |

Monorepo = multiple objects inside `projects`.

> This envelope is frozen by golden tests in `tests/golden/journey/`. Treat any
> diff there as a contract change and regenerate deliberately
> (`RHUMB_UPDATE_GOLDEN=1 uv run pytest tests/test_golden_journey.py`), never as
> incidental cleanup.

### CLI sample session

```bash
$ rhumb ./shop --journey
{
  "projects": [
    {
      "framework": "react-router",
      "root": "shop",
      "ends": {
        "/cart": [
          ["/search", "/product-details", "/cart"]
        ],
        "/checkout": [
          ["/search", "/product-details", "/cart", "/checkout"],
          ["/search", "/cart", "/checkout"]
        ]
      },
      "gaps": []
    }
  ]
}
```

With `--verbose`, stderr mirrors ends (grouped by destination) and lists gaps:

```text
  journeys: 3 → 2 ends
    /cart:
      /search → /product-details → /cart
    /checkout:
      /search → /product-details → /cart → /checkout
      /search → /cart → /checkout
  gaps: 1
    - nav target not in route tree: /legacy  (src/layout/AppSidebar.tsx:48)
```

---

## What it cannot do (gaps & limits)

Rhumb prefers a **flagged gap** over a silent wrong edge. Incomplete `ends` + non-empty `gaps` is expected — not a crash.

**Not covered today (typical gap sources):**

| Limit | Why |
|-------|-----|
| Runtime-only routes | Paths built only after fetch / feature flags / CMS |
| Fully dynamic targets | Values that cannot be derived statically (server/API state, arbitrary callbacks); statically evidenced alternatives are kept, ambiguous candidates stay gaps |
| Cross-package deep links | Nav in one package to a route owned by another (unless both scanned) |
| Vite + React without a router | Detected, but no router graph exists to extract; non-JS frontends are not detected |
| Auth / permission branches | Guard conditions are not evaluated. Statically resolvable redirects become possible edges; who *may* open a screen is not decided |
| Full TypeScript project typecheck | Default is tree-sitter syntax plus tsconfig/jsconfig path aliases; no full typechecker |
| Pixel / UX “screens” | We map **URL routes**, not visual screen names or analytics events |

**Backend endpoint limits (`--endpoints`):**

| Limit | Why |
|-------|-----|
| DRF `include(router.urls)` | ViewSet route expansion is not implemented — reported as a gap |
| Route factories | `def create_app(): app = FastAPI()` is not executed; its routes are unknown-router gaps unless the app is module-level |
| WebSocket routes | Not modelled as HTTP endpoints |
| Django verbs | Django encodes no methods at the URL layer, so `methods` is `[]` and the handler is the evidence |
| Client → endpoint linking | Frontend `fetch("/api/x")` is not yet matched to backend routes; canonical paths are ready for it |
| Non-Python backends | Go/Java/Ruby/PHP/C# extractors are not built |

**Also not claimed:**

- 100% of sidebar / marketing links will resolve
- Parity with the running app after every deploy (re-run extract after route changes)
- Replacement for E2E tests — this is static structure, not behavior

Read `gaps[].message` + `source_file` to see what to fix or ignore. Empty `gaps` means extract had nothing to flag — not that the product has no dark corners.

---

## Core types

| Type | Role |
|------|------|
| `JourneyGraph` | routes, edges, gaps, journeys, meta |
| `RouteNode` | one URL path + source file |
| `NavEdge` | link / navigate / redirect transition |
| `JourneyPath` | ordered URL steps (`/a → /b → /c`) |
| `JourneyGap` | unresolved target or conflict |
| `EndpointGraph` | endpoints, gaps, meta for one backend project + framework |
| `EndpointNode` | `METHODS /path` + handler + source evidence |
| `EndpointGap` | unresolved route path, include, mount, or file |

```python
from rhumb import JourneyGraph, RouteNode, NavEdge, Confidence
from rhumb import EndpointGraph, EndpointNode, EndpointGap
```

---

## How it works

Frontend journeys:

1. Detect frontend framework(s) from `package.json`
2. Extract routes (config AST, filesystem, generated route tree, or framework route files)
3. Scan navigation (`Link`, `routerLink`, `goto`, `navigate`, `redirect`, …) via tree-sitter (+ framework template/SFC parsers and TypeScript miss-path)
4. Enumerate journey paths, group by **end route**, attach **gaps** → JSON envelope

Python endpoints (`--endpoints`):

1. Detect backend projects from `pyproject.toml` / `requirements*.txt` / `Pipfile` / `setup.*` (import-scan fallback)
2. Parse each `.py` with `ast` — never import or execute it
3. Compose router/blueprint prefixes with include mounts (or walk the Django URLconf tree)
4. Normalize paths, attach **gaps** → JSON envelope

See `docs/journey-architecture.md` for the frontend plugin model and
`docs/endpoints-python.md` for backend extraction rules.

---

## License

MIT
