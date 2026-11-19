# Rhumb

> Constant-bearing journeys through your app.

Static **user journey** graphs from frontend source — routes, navigation edges, and concrete paths. No runtime. No LLM in the extract path.

### Live sample

Ran on the public [TanStack Router kitchen-sink](https://github.com/TanStack/router/tree/main/examples/react/kitchen-sink-file-based) example:

![rhumb CLI on TanStack kitchen-sink](examples/tanstack-kitchen-sink/demo.gif)

Checked-in output: [`examples/tanstack-kitchen-sink/journeys.json`](examples/tanstack-kitchen-sink/journeys.json) (`ends` + real `gaps` from dynamic nav). How to reproduce: [examples/tanstack-kitchen-sink/README.md](examples/tanstack-kitchen-sink/README.md).

## Framework support

| Framework | Status | Notes |
|-----------|--------|-------|
| React Router | **Supported** | Config / JSX routes + Link / navigate / redirect |
| TanStack Router | **Supported** | FS + `routeTree.gen.ts` + virtual routes + nav |
| Expo Router | **Supported** | Filesystem `app/` + Link / `router.*` |
| Vue Router | Coming soon | Stub registered — SFC + router TS planned |
| SvelteKit | Coming soon | Stub registered — `src/routes` + Svelte nav planned |
| Next.js | Coming soon | `app/` / `pages/` filesystem + Link / redirects |
| Remix | Coming soon | Filesystem routes + nav |
| Angular | Coming soon | TS `Routes` arrays |
| Vite + React (no router) | Coming soon | Thin / delegate when React Router present |

Detection already recognizes several of the “coming soon” stacks from `package.json`; journey extraction ships only for the **Supported** rows today.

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
```

Stdout is only the JSON envelope when you use `--journey` (verbose detail goes to stderr).

### Query mode (Wave 1: funnels)

```bash
# What leads to this route?
rhumb ./my-app --query "what leads to /checkout?"

# Same question, human-readable
rhumb ./my-app --query "what leads to /checkout?" --format text

# Skip the text parser
rhumb ./my-app --target /checkout

# Only count paths that start at a known route
rhumb ./my-app --target /checkout --scope from --from /cart

# CI: fail when there is no funnel
rhumb ./my-app --query "what leads to /nonexistent" --fail-on-empty   # exit 3
```

Every query returns one envelope (`schema_version: "1"`) with
`intent`, `answer`, `results[].data.funnels`, per-hop `evidence`, `capabilities`,
`unresolved`, and `gaps`. `--format text` is a view over that same envelope.

Two rules worth knowing:

- **Absence is labelled.** `no_path_in_graph` means the search was complete;
  `enumeration_truncated`, `entries_truncated`, and `no_path_within_max_depth`
  mean it was not. The CLI never says "unreachable" when the search was bounded.
- **Caps are per project.** `--top-k` limits what is shown; `paths_available`
  reports how many were found. Neither silently drops an answer.

Wave 1 does not extract analytics events, embed anything, or call a model.
`--intent locate` (and the other non-funnel intents) return an envelope that
reports the missing capability instead of guessing. The contract and its
deliberate deviations from the planning docs live in
[`src/rhumb/query/schema/README.md`](./src/rhumb/query/schema/README.md).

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

# Target parsed from text (rules only in Wave 1 — no model)
payload = query_codebase("./my-app", "what leads to /checkout?")
```

`query_funnel` never prints and never raises for "no paths": absence is reported
in `answer.path_count == 0` plus a typed `unresolved` reason. It raises
`ValueError` only for invalid input (bad caps, unknown `--from`).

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
| Fully dynamic targets | `navigate(variable)`, `to={href}` with no static string |
| Cross-package deep links | Nav in one package to a route owned by another (unless both scanned) |
| Non-JS / coming-soon frameworks | Detected sometimes; extract may be stub or skipped |
| Auth / permission branches | Who *may* open a screen is not modeled — only static graph edges |
| Full TypeScript project typecheck | Miss-path binder is opt-in; default is tree-sitter syntax only |
| Pixel / UX “screens” | We map **URL routes**, not visual screen names or analytics events |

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

```python
from rhumb import JourneyGraph, RouteNode, NavEdge, Confidence
```

## How it works

1. Detect frontend framework(s) from `package.json`
2. Extract routes (config AST, filesystem, or generated route tree)
3. Scan navigation (`Link`, `navigate`, `redirect`, …) via tree-sitter (+ TypeScript binder on miss)
4. Enumerate journey paths, group by **end route**, attach **gaps** → JSON envelope

See `docs/journey-architecture.md` for the plugin model.

## License

MIT
