# Rhumb semantic query plan (`rhumb --query`) — v3

**Status:** v4 — UX, pipeline, and universal output specified; critic pass 3 scored 8/10
**Goal:** answer natural-language questions about a frontend codebase using rhumb's existing static extraction, with local vectors instead of an LLM. When a query resolves to a route or event, return the journeys that lead to it.

## User-facing behavior

```bash
rhumb ./app --query "my activation event is user paying"
rhumb ./app --query "where is auth handled" --kind file
rhumb ./app --query "checkout" --scope from --from /signup
rhumb ./app --query "chekout" --kind route --top-k 3
```

- Raw natural language; no query grammar.
- Mixed result kinds: `event`, `route`, `journey`, `file`, `gap`, `framework`.
- Route and event results carry `funnels` (inbound paths).
- Ambiguous queries return top-K results with scores and evidence; rhumb never silently picks one.
- No LLM, no generation, no API calls. The only network access is a one-time model download, skippable with `--offline`.
- `--journey` and `--instrument` behavior stays unchanged.

## Locked decisions

| Decision | Choice |
|---|---|
| Query input | Raw natural language via `--query` |
| Retrieval | Hybrid lexical + vector, reciprocal rank fusion (RRF) |
| Encoder | `model2vec` static embeddings; default `minishlab/potion-code-16M-v2` |
| Index scope | Rhumb facts + file/symbol metadata, no source chunks |
| Events | PostHog + Segment + Firebase detectors, plus repeatable `--event-call` |
| Ambiguity | Top-K with scores and evidence |
| Funnels | Attached automatically for matched routes/events |
| Packaging | Optional `query` extra; lexical-only fallback without it |
| Path scope | `all_entries` by default for query mode, bounded and reported |
| Relevance | Absolute gate per kind, calibrated on a held-out set |

## Architecture

```
AnalysisContext (scanned files, framework detections)
        +
JourneyGraph[] (routes, edges, gaps, journeys)
        +
EventRecord[] (deterministic event scan)
        ↓
build_project_corpora() → per-project Document[]
   kinds: framework | route | journey | gap | event | file
        ↓
HybridIndex
   lexical: char 3–5 gram TF-IDF
   vector:  model2vec static embeddings
   fusion:  reciprocal rank fusion
        ↓
query_codebase()
   rank docs → absolute relevance gate → top-K
   route match  → funnels[route]
   event match  → linked routes → funnels[route]
        ↓
JSON envelope
```

## 0. User experience

### 0.1 Setup

```bash
# development
uv sync --group dev

# users
pip install rhumb

# one-time model provisioning (~33 MB), optional but explicit
rhumb --warmup
```

As shipped, the pinned model is part of the base install and semantic retrieval is
on by default. If the weights are absent, query mode falls back to lexical and
says so on stderr; `--require-vectors` turns that fallback into an error and
`--no-vectors` skips the encoder. (This section originally specified an optional
`rhumb[query]` extra; that extra still resolves but is empty.)

### 0.2 First run and steady state

First semantic run, on stderr only:

```text
rhumb: indexing 412 files, 37 routes, 6 events (2 projects)
rhumb: vector backend: minishlab/potion-code-16M-v2
rhumb: downloading model weights (32 MB, one time)
```

- stdout is still pure JSON; safe to pipe.
- Model weights go to the standard Hugging Face cache, not the repo.
- Later runs reuse the model and the query index cache; no download.
- Progress is shown only on a TTY. `--verbose` shows stage timings even when piped.
- No prompts. Ambiguity is resolved by top-K evidence, never by an interactive question.

### 0.3 Invocation patterns

| User intent | Command |
|---|---|
| Ask anything | `rhumb ./app --query "user paying"` |
| Only events | `rhumb ./app --query "paying" --kind event` |
| Events and routes | `rhumb ./app --query "paying" --kind event --kind route` |
| One result per kind | `rhumb ./app --query "paying" --per-kind --top-k 3` |
| Funnel from a known entry | `rhumb ./app --query "checkout" --scope from --from /signup` |
| Bounded all-entry funnels | `rhumb ./app --query "checkout"` (default) |
| Custom analytics wrapper | `rhumb ./app --query "paying" --event-call trackEvent` |
| CI, no lexical fallback | `rhumb ./app --query "paying" --require-vectors` |
| Offline, pre-cached model | `rhumb ./app --query "paying" --offline` |
| Ignore stale cache | `rhumb ./app --query "paying" --rebuild-index` |
| Human-readable output | `rhumb ./app --query "paying" --format text` |

### 0.4 Output modes

- `--format json` (default): one universal JSON envelope on stdout.
- `--format text`: a human renderer of the same envelope on stdout.
- `--verbose`: diagnostics on stderr only; never changes stdout.
- `--fail-on-empty`: exit 3 when the result list is empty.
- Default exit 0 even when the result list is empty, so scripts can inspect the envelope.

### 0.5 Diagnostics and errors

All diagnostics go to stderr.

```text
# no matches
No results passed the relevance threshold.
Try broader wording, --min-relevance 0.25, or --kind event.

# offline without model weights
Error: semantic query requires model weights, but none are cached.
Run once without --offline, or point --model at a local snapshot.

# no frontend project
Error: no frontend projects detected. Query mode needs at least one
detected framework; --instrument and --journey have the same requirement.

# cache rebuild
rhumb: cache manifest changed (3 files added, 1 removed); rebuilding index.
```

Exit codes:

| Code | Meaning |
|---|---|
| 0 | Query executed; `results` may be empty |
| 1 | Invalid CLI, path, model, cache, or I/O error |
| 3 | `--fail-on-empty` and `results` is empty |
| 130 | Interrupted by the user |

### 0.6 Human-readable example

```text
Query: my activation event is user paying
Backend: model2vec+lexical (cache hit)
Project: apps/web (react-router)

1. event payment_completed   score 0.91  relevance 0.42
   src/pages/Checkout.tsx:42  →  /checkout
   / → /cart → /checkout

2. route /checkout           score 0.78  relevance 0.38
   / → /cart → /checkout

Unresolved: 1 dynamic event name (src/lib/analytics.ts:18)
Use --format json for the full envelope.
```

### 0.7 Performance expectations

| Situation | Target |
|---|---|
| First run, cold model + cold index | seconds, with progress |
| Warm model + valid index cache | under 500 ms for the query |
| Cache miss only on documents | rebuild, no model download |
| `--no-cache` | always rebuild, still no model download if cached |

## 0.8 Query-to-output pipeline

The same pipeline runs for every query; flags only change filters and scope.

| Stage | What happens | Output | Failure behavior |
|---|---|---|---|
| 0. Parse | Validate path, flags, model options, mode exclusivity | `QueryOptions` | Exit 1 with a usage error |
| 1. Discover | `scan_project` + `detect_all_frameworks` | `AnalysisContext` | Exit 1 if no frontend project |
| 2. Extract | `extract_journeys`, event scan, project assignment | `JourneyGraph[]`, `EventRecord[]` | Non-fatal parse issues become `gaps`/`unresolved` |
| 3. Build docs | Route, event, journey, file, gap, framework documents | per-project `Document[]` | Unsupported files become path-only docs |
| 4. Index | Lexical index; load or compute document vectors; read cache | `HybridIndex` | Model/cache failure is fatal; corrupt cache rebuilds |
| 5. Query | Normalize query; lexical score; embed query; RRF; per-kind gate; top-K | ranked, gated `ScoredDoc[]` | No match → empty `results` + note |
| 6. Resolve | Event→route linking; attach funnels; attach file/journey evidence | enriched results | Ambiguity returns all candidates |
| 7. Serialize | One universal envelope; deterministic ordering | JSON or text | — |
| 8. Report | Write stdout; diagnostics to stderr; exit code | process result | — |

Determinism contract:

- Same source tree, model revision, and effective options produce byte-identical JSON (excluding stderr).
- Timings, cache hit/miss, and progress never enter the JSON envelope.
- Results sort by `score` desc, then `kind` asc, then `title` asc, then `id` asc.
- Model revision and package version are recorded in the envelope.

Cache points:

- Model weights: Hugging Face cache.
- Documents + vectors: rhumb user cache, content-hash manifest.
- Extraction itself is not cached in v1; it is the cheap stage relative to model load.

## 1. Project and monorepo assignment

`AnalysisContext.corpus` is global; the output is per project. The query layer builds one corpus per detected project.

Rules:

1. Sort `AnalysisContext.projects` by `root` depth descending.
2. Assign each file to the **deepest** `FrameworkDetection.root` that is a path prefix.
3. A parent project excludes files already assigned to a nested project, so no document is duplicated.
4. Files outside every detected project are skipped for file docs; events in those files are also skipped and reported as `unassigned`.
5. Route/event/file linking is **within one project root**. Cross-package links are out of scope and reported as `cross_package` in `unresolved`.
6. Deduplicate projects with the same root and framework.
7. Output projects sorted by relative root for deterministic JSON.

Acceptance: a fixture with `apps/web` and `packages/ui` produces two project blocks with no duplicate file docs, and an event in `packages/ui` links only to routes in that project.

## 2. Document model

```python
@dataclass(frozen=True)
class Document:
    doc_id: str          # stable: f"{kind}:{project_root}:{key}"
    kind: str            # framework | route | journey | gap | event | file
    title: str           # human label, also used for fuzzy matching
    text: str            # text that gets indexed
    project_root: str
    payload: dict        # JSON-ready evidence
```

| Kind | `title` | `text` | `payload` |
|---|---|---|---|
| `framework` | framework id | id, routing style, root, signals | detection |
| `route` | URL path | path tokens, component, page file, layout, linked event names | route fields + `funnels` |
| `journey` | `"A → B → C"` | steps + end route | `steps`, `end` |
| `gap` | gap message | message + source file | gap fields |
| `event` | event name or callee | name tokens, callee, source file, linked route paths | event fields + `linked_routes`, `link_method`, `funnels` |
| `file` | relative path | path tokens, parent dirs, stem, imports, top-level symbols | path, symbols, imports |

File docs use only `.ts/.tsx/.js/.jsx/.mjs/.cjs/.vue/.svelte`. Lockfiles, `*.min.js`, minified bundles, and generated output are excluded.

## 3. Event extraction

### 3.1 Import bindings

Use a new `extract_import_bindings()` helper in `journeys/parse_js.py` (or a local tree-sitter pass in `events.py`) that returns:

```python
{
  "local_name": {
    "module": "posthog-js",
    "imported": "default" | "capture" | "*",
    "kind": "default" | "named" | "namespace",
  }
}
```

This preserves named aliases, e.g. `import { capture as phCapture } from "posthog-js"`.

### 3.2 Detector table

| Detector | Module patterns | Local bindings | Callee shapes | Event arg |
|---|---|---|---|---|
| PostHog | contains `posthog` | default/named/namespace | `binding.capture(...)`, bare named `capture`/alias | arg 0 |
| Segment | contains `segment` or `@segment` | default/named/namespace | `binding.track(...)`, bare named `track`/alias | arg 0 |
| Firebase | `firebase/analytics` | named `logEvent` or alias | `logEvent(...)` / alias | arg 0 |
| Custom | none | none | exact `--event-call callee` | arg 0 |

A detector only fires when its module is imported in that file, except for explicit `--event-call`.

### 3.3 Name resolution

Resolve the event-name expression in this order, with a shared `resolve_static_string()` helper:

1. String literal.
2. Template string with no `${`.
3. Identifier → same-file `const`/`let` string map.
4. Member expression → same-file object literal property (`EVENTS.PAYMENT`).
5. Imported identifier → `follow_export` → RHS string/object, then property lookup if needed.
6. One-hop re-export/barrel resolution (`export { EVENTS } from "./events"`), with a cycle guard and max 2 hops.
7. Otherwise `dynamic=True` and an `unresolved` row.

Object argument form: `{ event: <resolved> }`.

### 3.4 Wrappers and dedupe

- `--event-call trackEvent` matches direct wrapper call sites and resolves the first argument using §3.3.
- Hardcoded captures inside wrapper files are still recorded; if no route links, `link_method: "none"` and a note says the capture lives in a shared wrapper.
- Wrappers that forward a non-literal parameter from the page are out of scope; they land in `unresolved`.
- Deduplicate events by `(project_root, name, source_file, source_line)`. Do not merge different source locations just because the name matches.

Acceptance tests: default/named/aliased/namespace imports; string, same-file const, object const, imported const, barrel re-export; dynamic argument; wrapper call site; hardcoded wrapper capture.

## 4. Event → route linking

Build a framework-aware route map before linking.

| Framework | Page file source |
|---|---|
| React Router | Resolve `route.component` to a page module; if unresolved, use component stem |
| TanStack Router | `route.component` (usually `source_file`) |
| Expo Router | `route.component` (`source_file`) |
| Unknown | `source_file` only if it maps to exactly one route |

Shared config files are never treated as page files. If a source file maps to more than one route, use component/page resolution instead.

Link methods, in order:

1. `page_file` — normalized event source equals the route page file.
2. `layout` — event source equals a layout file; link to all routes using that layout.
3. `component_stem` — normalized stems match (`Checkout.tsx` ↔ `Checkout`).
4. `none`.

Return all candidate routes for a method; never collapse a shared component to one route. Include `link_method` and `link_confidence` (`high` for page file, `medium` for layout/stem, `none`).

Lazy/generated routes: if the component cannot be resolved to a file, use the component stem and mark `link_confidence: "medium"`. Test a lazy route and a generated route tree.

Acceptance tests: React Router config route with component path; TanStack/Expo file route; shared layout event; shared component across two routes; lazy route; event in a config file that must not link to every route.

## 5. Retrieval and relevance

### 5.1 Normalization

One `normalize_text()` function used for both documents and queries:

- lowercase
- split camelCase, kebab-case, snake_case
- replace path separators with spaces
- strip punctuation
- collapse whitespace

### 5.2 Lexical

- Char 3–5 gram TF-IDF, pure Python.
- Cosine similarity.
- `difflib.SequenceMatcher` as a tie-break for short identifiers.
- No new dependency.

### 5.3 Vector

```python
class Encoder(Protocol):
    def encode(self, texts: list[str]) -> list[list[float]]: ...
```

- Default: `model2vec.StaticModel.from_pretrained(MODEL_NAME, revision=MODEL_REVISION)` if supported; otherwise load a pinned local snapshot and record the commit.
- Batch-encode docs and query.
- `MODEL_NAME`, `MODEL_REVISION`, and `MODEL2VEC_VERSION` are constants in `src/rhumb/query/model.py`.
- Record all three in output.

### 5.4 Fusion and absolute gate

- **Ranking:** reciprocal rank fusion, `k=60`; raw RRF determines order.
- **Absolute relevance:** `relevance = max(vector_cosine, lexical_cosine)`.
- **Per-kind thresholds** (initial values, calibrated before release):

```python
DEFAULT_MIN_RELEVANCE = {
    "event": 0.32,
    "route": 0.35,
    "file": 0.28,
    "journey": 0.35,
    "gap": 0.30,
    "framework": 0.35,
}
```

- A result passes only if `relevance >= threshold[kind]`.
- `--min-relevance F` overrides all kinds; no `--min-score` alias.
- If nothing passes, return `results: []` and an `unresolved` note. Never lower the gate to fill top-K.
- `score` in output is normalized RRF for display (0–1 within the query); `relevance` is the absolute gate value.
- `--per-kind` runs top-K independently per kind; default is a single fused top-K across kinds.

### 5.5 Calibration

Add `scripts/calibrate_relevance.py`:

1. Load `tests/eval/queries_calibration.json` (positive and negative queries).
2. For each kind, compute score distributions for relevant vs irrelevant docs.
3. Choose the threshold with false-positive rate ≤ 5% and maximum F1.
4. Print a ready-to-paste `DEFAULT_MIN_RELEVANCE` block.
5. Calibration and acceptance sets are **separate**; never tune on the acceptance set.

Run calibration once per model revision and commit the resulting constants. Document the commit hash in `src/rhumb/query/model.py`.

## 6. Funnel attachment

- `scope="from"`: `build_journeys(start=from_route)`.
- `scope="default"`: existing `ends` behavior.
- `scope="all_entries"` (query default):
  1. Build the forward adjacency for the graph.
  2. Entry routes = non-wildcard routes with no inbound explicit edges, plus `/` and any index route. Routes reachable only through shared chrome (edges with `from_path=None`) are still entries by this definition.
  3. Run `build_journeys` per entry with `max_depth`, `max_paths_per_entry`.
  4. Keep paths whose final step is a matched target.
  5. Deduplicate, sort longest-first then lexical, cap at `max_paths_total`.
  6. Report the effective scope in `filters.scope`, plus `entries_considered`, `truncated`, and `entry_routes`.
- Cap entries (default 50) and total paths (default 200). If the cap is hit, set `truncated: true`; never silently omit.
- If a matched route has no inbound paths, return `[]` plus a note. Do not fabricate a path.

Acceptance tests: default start; `--from`; entry route that is not `/`; auth-gated target; shared sidebar; no inbound path; cap/truncation flags.

## 7. Index hygiene, cache, and performance

### 7.1 Scanning

Extend `SKIP_DIRS` in `framework.py` with:

```
.next, out, coverage, .turbo, storybook-static, vendor, .output
```

File docs exclude lockfiles (`package-lock.json`, `yarn.lock`, `pnpm-lock.yaml`, `bun.lockb`), `*.min.js`, and generated bundles. Per-file size cap: 512 KB. Total document cap: 5,000; report `truncated`.

`extract_symbols()` in `journeys/parse_js.py`:

- top-level function, class, variable declarator names
- exported declarations and interfaces/types/enums
- sorted unique names
- skip anonymous/default expressions without names
- parse failure → path-only doc
- `.vue`/`.svelte` → path-only until SFC parsers land

### 7.2 Cache

Location (no third-party dependency):

- Windows: `%LOCALAPPDATA%\rhumb\cache\<project_hash>\<model_hash>.json`
- POSIX: `${XDG_CACHE_HOME:-~/.cache}/rhumb/cache/<project_hash>/<model_hash>.json`

Schema:

```json
{
  "schema": 1,
  "builder_version": "1",
  "project_root": "apps/web",
  "model": {
    "name": "minishlab/potion-code-16M-v2",
    "revision": "<hf-commit>",
    "model2vec": "0.10.0"
  },
  "manifest": {
    "files": { "src/App.tsx": { "size": 1234, "sha256": "..." } },
    "hash": "sha256-of-sorted-manifest"
  },
  "documents": [],
  "vectors": { "doc_id": [0.1, 0.2] }
}
```

- Fast path: if size + mtime unchanged, trust the cached hash; otherwise rehash.
- Manifest hash covers the sorted `(relpath, size, sha256)` list, so added/removed files invalidate.
- Atomic write: temp file + `os.replace`.
- Concurrent writers: lock file with exclusive create; if the lock is held, skip cache write and continue.
- Corrupt or schema-mismatched cache: ignore and rebuild.
- Store extracted metadata and vectors only; never raw source or raw event snippets.
- `--no-cache` disables read/write; `--rebuild-index` ignores existing cache.

### 7.3 Offline / model matrix

A document-vector cache cannot replace the query encoder: every semantic query must embed the query text. Offline operation therefore requires the **model weights** to be cached locally. The document-vector cache is only an optimization for the document side.

| Model weights cached | Doc-vector cache | `--offline` | Behavior |
|---|---|---|---|
| yes | valid | either | hybrid; reuse cached doc vectors, encode the query |
| yes | missing/stale | either | rebuild docs/vectors; hybrid (no network needed) |
| no | any | yes | **error**: query encoder unavailable; document vectors alone cannot encode the query |
| no | any | no | lexical-only, `"backend": "lexical"`, stderr warning |

Add `--require-vectors` to turn the lexical fallback into an error for CI or scripted use. The error message for the offline/model-missing case must name the model and show how to pre-cache it.

### 7.4 Performance

- Budget after measurement, not before:
  - cold index (1,000 docs) ≤ 10 s
  - warm index load ≤ 300 ms
  - warm query ≤ 500 ms
  - memory ≤ 200 MB
- Add `scripts/bench_index.py` reporting cold/warm build and query latency.
- If cold build exceeds the budget, reduce the default document cap or require `--rebuild-index` explicitly; do not ship an unbounded scan.
- `all_entries` enumeration is measured separately; cap entries/paths if it dominates.

## 8. CLI and API

```python
query_codebase(
    path, query, *,
    top_k=5,
    per_kind=False,
    min_relevance=None,          # None → calibrated per-kind defaults
    kinds=None,
    scope="all_entries",         # default | from | all_entries
    from_route=None,
    max_depth=5,
    max_paths_per_entry=40,
    max_paths_total=200,
    max_entries=50,
    model=MODEL_NAME,
    offline=False,
    require_vectors=False,
    cache=True,
    rebuild_index=False,
    event_calls=(),
) -> dict
```

CLI flags:

| Flag | Behavior |
|---|---|
| `--query TEXT` | Query mode; mutually exclusive with `--journey`/`--instrument` (clear error) |
| `--format json\|text` | Default `json`; `text` renders the same envelope for humans |
| `--kind KIND` | Repeatable kind filter |
| `--top-k N` | Default 5 |
| `--per-kind` | Top-K independently per kind |
| `--min-relevance F` | Overrides calibrated per-kind thresholds |
| `--scope default\|from\|all_entries` | Default `all_entries` |
| `--from ROUTE` | Required when `--scope from` |
| `--max-depth`, `--max-paths`, `--max-paths-total`, `--max-entries` | Enumeration caps |
| `--model NAME` | Encoder override |
| `--offline` | No model download |
| `--require-vectors` | Error instead of lexical fallback |
| `--no-cache` | Disable cache |
| `--rebuild-index` | Ignore existing cache |
| `--event-call CALLEE` | Repeatable custom detector |
| `--fail-on-empty` | Exit 3 when `results` is empty |
| `--verbose`, `-v` | Stage timings, cache status, ranks, entry/truncation details on stderr |

## 9. Output schema (frozen): one universal envelope

Every query returns the same top-level shape, regardless of result kinds. `kind` is the discriminator; `data` carries kind-specific fields. There are no per-kind envelopes.

```json
{
  "schema_version": "1",
  "mode": "query",
  "query": "my activation event is user paying",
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
    "scope": "all_entries",
    "from": null,
    "max_depth": 5,
    "max_paths_per_entry": 40,
    "max_paths_total": 200,
    "max_entries": 50
  },
  "projects": [
    {
      "framework": "react-router",
      "root": "apps/web",
      "entries_considered": 4,
      "entry_routes": ["/", "/login", "/pricing", "/settings"],
      "truncated": false
    }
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
        "funnels": {
          "/checkout": [["/", "/cart", "/checkout"]]
        }
      }
    },
    {
      "kind": "route",
      "id": "route:apps/web:/checkout",
      "title": "/checkout",
      "project_root": "apps/web",
      "framework": "react-router",
      "score": 0.78,
      "relevance": 0.38,
      "data": {
        "route": "/checkout",
        "component": "pages/Checkout.tsx",
        "page_file": "src/pages/Checkout.tsx",
        "layout": "AppLayout",
        "is_index": false,
        "is_wildcard": false,
        "confidence": "high",
        "source_file": "src/App.tsx",
        "source_line": 31,
        "funnels": {
          "/checkout": [["/", "/cart", "/checkout"]]
        }
      }
    }
  ],
  "unresolved": [],
  "gaps": []
}
```

### 9.1 Top-level fields

| Field | Meaning |
|---|---|
| `schema_version` | Envelope compatibility version; starts at `"1"` |
| `mode` | Always `"query"` |
| `query` | Original query text |
| `backend` | `"model2vec+lexical"` or `"lexical"` |
| `model` | `{name, revision, model2vec}`, or `null` in lexical-only mode |
| `filters` | Effective options after defaults and calibration |
| `projects` | Detected project metadata, sorted by `root` |
| `counts` | Returned result count per kind |
| `results` | Ranked, gated results (may be empty) |
| `unresolved` | Non-fatal issues: dynamic event names, cross-package links, no-match note |
| `gaps` | Journey extraction gaps, with `project_root` |

### 9.2 Common result fields

| Field | Meaning |
|---|---|
| `kind` | `event`, `route`, `journey`, `file`, `gap`, or `framework` |
| `id` | Stable document ID; safe for caching and diffing |
| `title` | Human label; the route path, event name, file path, etc. |
| `project_root` | Relative project root |
| `framework` | Detected framework for that project |
| `score` | Normalized RRF (0–1 within this query) for ordering/display |
| `relevance` | Absolute gate value used for filtering |
| `data` | Kind-specific payload; see below |

### 9.3 Kind-specific `data`

| Kind | `data` fields |
|---|---|
| `event` | `name`, `callee`, `source_file`, `source_line`, `linked_routes`, `link_method`, `link_confidence`, `funnels` |
| `route` | `route`, `component`, `page_file`, `layout`, `is_index`, `is_wildcard`, `confidence`, `source_file`, `source_line`, `funnels` |
| `journey` | `steps`, `end` |
| `file` | `path`, `symbols`, `imports` |
| `gap` | `message`, `source_file`, `source_line`, `confidence` |
| `framework` | `framework`, `routing_style`, `confidence`, `signals`, `root`, `package_name` |

`funnels` shape: `{ "<route>": [["<step>", "<step>", ...], ...] }`. It is present on `event` and `route` results, and empty when no inbound path exists.

### 9.4 `unresolved` and `gaps`

```json
"unresolved": [
  {
    "kind": "event",
    "project_root": "apps/web",
    "message": "dynamic event name",
    "source_file": "src/lib/analytics.ts",
    "source_line": 18
  },
  {
    "kind": "cross_package",
    "project_root": "apps/web",
    "message": "event links to a route in packages/ui; cross-package linking is out of scope",
    "source_file": "apps/web/src/pages/Checkout.tsx"
  },
  {
    "kind": "query",
    "project_root": null,
    "message": "no results passed the relevance threshold"
  }
]
```

```json
"gaps": [
  {
    "project_root": "apps/web",
    "message": "nav target not in route tree: /legacy",
    "source_file": "src/layout/AppSidebar.tsx",
    "source_line": 48,
    "confidence": "medium"
  }
]
```

### 9.5 Stability rules

- `results` sort by `score` desc, then `kind` asc, then `title` asc, then `id` asc.
- `projects`, `counts`, `unresolved`, and `gaps` have deterministic ordering.
- Timings, cache hit/miss, and progress are stderr only; they never appear in JSON.
- Empty `results` means nothing passed the relevance gate; it does not mean the query failed.
- `--format text` renders this envelope; it does not create a second data model.

## 10. Testing and evaluation

### 10.1 Unit and integration

- Event detectors: default/named/aliased/namespace imports; string, const, object const, imported const, barrel re-export; dynamic; wrapper call site; hardcoded wrapper capture.
- Route linking: RR config component path; TanStack/Expo file route; layout; shared component; lazy route; generated route tree; config file must not link to all routes.
- Index: `extract_symbols` forms, parse failure, `.vue`/`.svelte` path-only, size cap, lockfile exclusion, `SKIP_DIRS`.
- Retrieval: typo, synonym, RRF ordering, absolute gate/no-match, per-kind filter, per-kind top-K.
- Funnels: default, from, all_entries, auth-gated target, shared sidebar, cap/truncation, no inbound path.
- Cache: hit, manifest miss on add/remove/change, corrupt cache, concurrent lock, `--no-cache`, `--rebuild-index`, offline matrix.
- Monorepo: two-package fixture, no duplicate docs, event assignment, cross-package unresolved.
- Windows path normalization: `\` vs `/`, camelCase, kebab-case.

### 10.2 Golden evaluation

Create:

```
tests/eval/
  fixture_app/            # React Router fixture with routes, events, shared layout
  fixture_monorepo/       # apps/web + packages/ui
  queries_calibration.json
  queries_acceptance.json
  run_eval.py
```

Query schema:

```json
[
  { "query": "user paying", "kind": "event", "expected": ["payment_completed"], "top_k": 3 },
  { "query": "chekout", "kind": "route", "expected": ["/checkout"], "top_k": 1 },
  { "query": "where is auth handled", "kind": "file", "expected": ["src/auth/AuthProvider.tsx"], "top_k": 3 },
  { "query": "quantum flux capacitor", "expected": [], "top_k": 5 }
]
```

- `pytest -m eval` (or `python tests/eval/run_eval.py`) runs against the real model and requires the `query` extra.
- Default CI runs unit/integration only, with a fake encoder and no network.
- Acceptance: route/event top-1 ≥ 0.7 and top-3 ≥ 0.9; file top-3 ≥ 0.8; zero false positives on empty-expected queries.
- Calibration uses `queries_calibration.json`; acceptance uses `queries_acceptance.json`. They must not overlap.

## 11. Security and privacy

- Local embeddings; source code is not sent to a hosted service.
- First run downloads model weights from Hugging Face; documented.
- Cache stores extracted metadata and vectors, not raw source or raw event snippets.
- Validate model/cache paths; no shell interpolation of query text.
- Cache files are written atomically and only under the user cache directory.

## 12. Alternatives considered

| Alternative | Why not |
|---|---|
| Lexical only | Misses “paying” → “checkout” |
| LLM query parser | Violates no-LLM constraint |
| FAISS/vector DB | Corpus is small; in-memory cosine is enough |
| Full source chunking | Larger scope; defer until metadata search is validated |
| Reverse DFS from target | Shared nav-edge semantics are subtle; per-entry enumeration reuses tested behavior |
| Normalized RRF threshold | Top result always passes; replaced by absolute per-kind gate |
| mtime-only cache | Fragile across git operations; content hash is authoritative |

## 13. Risks and mitigations

| Risk | Mitigation |
|---|---|
| Model quality on short route/event text | Golden eval; per-kind thresholds; `--model` override |
| Event constants/wrappers | Static constant/object/barrel resolution; `--event-call`; unresolved rather than guessed |
| Shared config linking | Page-file map; shared config never a page; layout map |
| `all_entries` cost/path explosion | Caps, `truncated`, benchmark; reduce defaults if needed |
| Monorepo ambiguity | Deepest-root assignment; cross-package unresolved |
| Cache staleness | Content-hash manifest; atomic writes; `--rebuild-index` |
| Optional dependency | Lazy import; lexical fallback; `--require-vectors` |
| Generated/vendor noise | Extended `SKIP_DIRS`; doc filters; caps |
| Model drift | Pinned revision; recorded versions; calibration per revision |

## 14. Files and ownership

Use a `query/` package, not a single `query.py`, because the module needs separate model, cache, index, and document concerns. Do not create both `query.py` and `query/`.

| Path | Responsibility |
|---|---|
| `src/rhumb/query/__init__.py` | Public `query_codebase()` entry point |
| `src/rhumb/query/documents.py` | `Document`, project assignment, route/journey/gap/file/framework docs |
| `src/rhumb/query/index.py` | Lexical index, vector adapter, RRF, per-kind gate |
| `src/rhumb/query/model.py` | `MODEL_NAME`, pinned revision, `model2vec` adapter, version recording |
| `src/rhumb/query/cache.py` | Cache schema, manifest hashing, atomic writes, lock handling |
| `src/rhumb/query/funnels.py` | `default`/`from`/`all_entries` path attachment |
| `src/rhumb/events.py` | Event detectors, import bindings, static-string resolution, route linking |
| `src/rhumb/journeys/parse_js.py` | Add `extract_import_bindings()` and `extract_symbols()` |
| `src/rhumb/framework.py` | Extend `SKIP_DIRS` |
| `src/rhumb/cli.py` | Query flags and mode dispatch |
| `src/rhumb/__init__.py` | Export `query_codebase` |
| `pyproject.toml` | Optional `query` extra |
| `scripts/calibrate_relevance.py` | Threshold calibration |
| `scripts/bench_index.py` | Cold/warm/query benchmark |
| `tests/test_events.py` | Event detector and linking tests |
| `tests/test_query.py` | Documents, retrieval, gate, cache, monorepo, paths |
| `tests/eval/` | Fixture apps, calibration/acceptance queries, eval harness |
| `README.md`, `AGENTS.md` | Usage, optional extra, model/offline/cache notes |

## 15. Implementation order

1. **Index hygiene and docs** — extend `SKIP_DIRS`, filter file docs, add `extract_symbols`, document builders, monorepo assignment, tests.
2. **Events** — import bindings, detector table, static-string resolution, route→page/layout map, dedupe, tests.
3. **Retrieval** — normalization, lexical, RRF, per-kind absolute gate, calibration script, tests.
4. **Vectors and cache** — model adapter, pinned revision, cache schema/manifest/atomic write, offline matrix, tests.
5. **Funnels and CLI/API** — all_entries, caps, output schema, flags, tests.
6. **Evaluation and docs** — golden fixtures, calibration/acceptance sets, benchmark, README, AGENTS.md.
7. **Critic pass 3** — re-score against the 8/10 gate.

## 16. Non-goals

- Prose answers or explanations.
- Full source chunking or per-function embeddings.
- LLM generation, API keys, or hosted inference.
- Backend-defined event names.
- Exhaustive graph reachability outside the bounded `all_entries` scope.
- Cross-package event→route linking.
- Replacing `--instrument`; it remains a stub.
