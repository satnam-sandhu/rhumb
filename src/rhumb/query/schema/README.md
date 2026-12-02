# Query envelope v1 — contract notes

`query-envelope.v1.json` is the authoritative JSON Schema for every `--query`
result. Tests load it from the installed package (`importlib.resources`), and it
ships inside the wheel.

This file is the **authoritative diff** between that schema and the planning docs
(`docs/rhumb-semantic-query-plan.md` §9, `docs/rhumb-platform-plan.md` §2.2/§5).
If a later wave changes the contract, change the schema and record it here.

## Versioning policy

- **Additive, optional keys** are a documentation change, not a `schema_version`
  bump. The schema deliberately keeps `additionalProperties: false` on fixed
  objects and open `additionalProperties: {type: integer}` on `counts`, so new
  result kinds can appear without breaking validation.
- **Breaking changes** (removing/renaming a key, changing a value's meaning,
  making an optional key required) require `schema_version: "2"` and a new file.
- Open vocabularies (`backend`, `intent`, `unresolved[].kind`, `counts` keys) are
  **strings**, not enums, for exactly this reason. The current vocabulary is
  listed below and enforced by `Literal`-style constants in Python.

## Vocabulary

| Field | Values in Wave 3 |
|---|---|
| `backend` | `journey_graph` (exact funnel), `lexical`, `model2vec+lexical` |
| `intent` | `funnel`, `locate` (recognised but unavailable: `architecture`, `impact`, `runtime`) |
| `capabilities[].status` | `used`, `skipped`, `unavailable`, `failed` |
| `capabilities[].id` | `journey_graph`, `event_graph`, `semantic_search`, `code_graph`, `runtime_validation` |
| `results[].kind` | `route`, `event`, `file`, `framework`, `gap` (no `journey` kind in Wave 3) |
| `unresolved[].kind` | `target_not_found`, `ambiguous_target`, `no_inbound_edges`, `entries_truncated`, `enumeration_truncated`, `no_path_within_max_depth`, `no_path_in_graph`, `missing_edge_evidence`, `framework_not_registered`, `capability`, `event_not_found`, `event_not_found_incomplete`, `event_unlinked`, `event_scan_incomplete`, `unassigned`, `no_results`, `no_results_incomplete`, `semantic_search_limited`, `kind_hint_unmet`, `index_truncated` |
| `evidence[].analyzer` | `journey_graph`, `event_graph`, `document_builder` |
| `evidence[].method` | `route_definition`, `nav_edge:<kind>` (`link`, `navigate`, `nav_config`, `redirect`, `filesystem`, `anchor`), `event_capture:<detector>`, `event_link:<method>`, `file_document`, `framework_detection`, `journey_path`, `gap_record` |
| `data.links[].method` | `page_file`, `layout`, `component_stem` |
| `data.call_sites[].detector` | `posthog`, `segment`, `firebase`, `custom` |
| `filters.event_calls` | optional; present only when non-empty |

## Recorded deviations from the planning docs

1. **`data.funnels` values are path objects, not arrays of step strings**
   (semantic-plan §9.3 shows `[["/", "/cart"]]`). Each path is
   `{steps, confidence, edges[], entry, target}` so a consumer can cite the edge
   that justifies each hop. Bare arrays cannot carry per-transition evidence.
   **Wave 2 event results must reuse this shape** — do not add a second path
   representation.
2. **`counts` is per-kind only** (`{"route": n}`). Total path counts live in
   `answer.path_count` / `answer.paths_available`, because `path` is not a
   result kind.
3. **`score`-desc ordering applies only when retrieval participated.** Exact
   targets keep `score`/`relevance` `null` and the frozen Wave 1 ordering
   `(kind, project_root, title, id)`. Locate and retrieval-resolved funnels sort
   by `score` desc, then the same key (see deviation 29).
4. **Added keys** required by the platform plan but absent from §9:
   `intent`, `intent_confidence`, `capabilities`, `rhumb_version`,
   `answer.paths_available`, `projects[].total_entries`, `results[].data.truncated`,
   `results[].data.depth_limited`, `results[].data.paths_available`,
   `funnels[*].edges[].shared_chrome`.
5. **`backend: "journey_graph"`** extends the §9 vocabulary (there is no
   retrieval backend in Wave 1; reporting `lexical` would be a lie).
6. **`project_root` is the POSIX path relative to the analysed root**, with `"."`
   for the root package. The legacy `--journey` envelope keeps
   `projects[].root = <directory name>`. The two conventions are intentionally
   different; query ids need monorepo uniqueness.
7. **`--max-paths` is exposed** (per-entry DFS cap), matching semantic-plan §8,
   so truncation messages name a flag that actually changes the outcome.
8. **`print_prerequisites` writes to stderr.** It is exported from
   `rhumb/__init__.py`, so this is an API-visible change, recorded in the
   CHANGELOG. It fixes `-v` polluting `--journey` stdout.
9. **`query_codebase(..., route=...)`** accepts an explicit target for the CLI's
   `--target`. The approved signature had no target override; the CLI needs one
   to answer `--target /checkout` without inventing query text. This adds no
   second grammar: text parsing still lives only in `query/intent.py`.
10. **Ambiguous case-insensitive matches return no results**, only an
    `ambiguous_target` row listing every candidate. Returning one result per
    candidate would make `answer.subject` ambiguous, which the envelope cannot
    express.

## Wave 2 deviations (event graph)

11. **Event results are a first-class kind, not route results with extra keys.**
    `results[].kind = "event"` with a closed `eventData` def. `data.links[]`
    (`{route, method, confidence}`) replaces the single `link_method` /
    `link_confidence` from semantic-plan §9.3: one event can be linked by
    `page_file` to one route and by `component_stem` to another, which a single
    value cannot express. `linked_routes[]` is kept as a derived convenience.
12. **One event result per `(project, name)`**, carrying every call site in
    `data.call_sites[]`, with a stable id `event:{project_root}:{name}`. The
    planning docs show a per-call-site id; a stable id survives a new call site
    being added earlier in the file. Per-site identity is still available.
13. **`answer.subject` is a union**: `{kind:"route", route}` (byte-identical to
    Wave 1) or `{kind:"event", name, project_root, linked_routes}`. With the same
    event name in two projects there is one result per project; the subject names
    the first project by sorted root, and `answer.project_roots` lists all.
14. **`capabilities[].event_graph` reports `used` / `skipped`**, never
    `unavailable`, from Wave 2 on: availability is per build, usage is per query.
    A route-only query therefore says `skipped` with reason
    `"no event target in this query"`. This, plus `results[].data.page_file`
    becoming non-null when derivable, are the **only** route-answer changes in
    Wave 2, and `tests/test_query_contract_drift.py` enforces that.
15. **`filters.event_calls` is optional**, absent (not null) when empty. Adding
    it to `filters.required` would be breaking under this file's own policy, so
    it is not required.
16. **Absence is a coverage claim, not a name claim.** `event_not_found` is only
    emitted when the scan was complete. If any file was oversize, unsupported
    (`.vue`/`.svelte`), unparsable, unassigned to a project, or produced a
    dynamic name, the row is `event_not_found_incomplete` instead. Those gaps are
    also disclosed with `event_scan_incomplete` / `unassigned` rows even when the
    query does answer.
17. **`event_unlinked` is not path absence.** When an event resolves but no route
    is linked, no `no_path_*` row is emitted: journeys were never computed. The
    `cross_package` kind from semantic-plan §9.4 is **not emitted in Wave 2** —
    without a cross-project import graph it cannot be observed honestly, so an
    out-of-project candidate surfaces as `event_unlinked` with a note. It is
    reserved for Wave 6.
18. **Custom detectors are a documented, reported input.** `--event-call` is
    exact-callee matching with no module requirement; the effective set appears
    in `filters.event_calls` so an answer is reproducible from its envelope.
19. **Firebase supports both call shapes**: `logEvent("name", params)` (arg 0)
    and `logEvent(analytics, "name", params)` (arg 1 when arg 0 is not a string).
    The planning docs only describe arg 0, which misses the common form.
20. **Name resolution confidence is per evidence row.** A literal or same-file
    constant is `high`; an imported constant, a barrel re-export, or a renamed
    bare import is `medium`. The link confidence is separate and reflects the
    linking method (a page file that exists on disk is `high`).

## Semantics worth knowing

### Caps and truncation

`top_k` and `max_paths_total` are **per project**. `truncated` is one computed
boolean (`entries_truncated OR any per-entry clip OR total cap hit`) projected
onto both `projects[].truncated` and `results[].data.truncated`. `top_k` is a
display cap and never sets `truncated`; `paths_available` reports the count
before it, so nothing is silently omitted.

`max_depth` counts **edges**, so a bounded path can have `max_depth + 1` steps.

### Absence is not one thing

The reason chain runs in this order, and only the last is a proof:

```
target_not_found          route is not in the project's route table
no_inbound_edges          no NavEdge targets it
entries_truncated         entry cap dropped entries -> absence unproven
enumeration_truncated     a per-entry cap cut the DFS -> absence unproven
no_path_within_max_depth  search was depth-bounded -> absence bounded
no_path_in_graph          fully searched -> absence provable in the model
```

Only `no_path_in_graph` may be read as "there is no path". The text renderer
never prints "unreachable" for the bounded or unproven cases.

### Events

- `data.funnels` is keyed by *linked route*, so a layout event has several keys.
  Each value is the same `pathObject` list a route result uses — never a second
  path representation.
- `answer.path_count` / `paths_available` are summed across linked routes, and
  `truncated` / `depth_limited` are OR-ed. `answer.confidence` is the weakest
  across routes.
- `event_unlinked` means the event exists but no route explains it. Do not read a
  zero `path_count` as "no inbound paths" unless a `no_path_*` row is also
  present.
- A linked route that has no inbound path still emits that route's own absence
  kind, with the route named in the message, so the per-route reason is never
  lost in the merge.

### Coverage

Event scanning reports what it could not see: `skipped_unsupported`
(`.vue`/`.svelte`), `skipped_over_size` (> 512 KB), `parse_failures` (including
non-UTF-8 source), `dynamic_names`, and files outside every detected project.
Any of those makes the scan incomplete, which changes `event_not_found` into
`event_not_found_incomplete`. This is the same rule as `no_path_in_graph`: only
a complete search may be phrased as absence.

### Evidence

A transition (`edges[i]`) carries **every** candidate `NavEdge` for that
`(from, to)` pair, sorted by `(source_file, source_line)`. This is a documented
superset: when two links justify one hop, both are reported and
`edges[i].confidence` is the weakest of them. `path.confidence` is the weakest
of all transitions plus the entry and target route confidences.

### Known artifact: shared chrome

Edges with `from_path is None` (sidebars, global nav) are attributed to whichever
entry route is being enumerated. With `all_entries`, a global sidebar therefore
produces one near-identical path per entry. This is inherited behaviour from
`journeys/paths.py`, kept deliberately: attributing shared chrome to every layout
sibling would explode into a clique. It is not de-duplicated because the paths
are genuinely distinct starting points.

Every hop whose evidence includes a `from_path is None` edge is marked
`"shared_chrome": true`, and the text renderer appends `[shared chrome]`. Read
that flag before believing the first step of a path is page-specific.

## Wave 3 deviations (locate + retrieval)

21. **`answer` is a `oneOf` (`funnelAnswer` | `locateAnswer`), still
    `schema_version: "1"`.** A funnel answer keeps its exact shape, so every
    older document remains valid; `tests/test_query_contract_drift.py` validates
    the Wave 1 golden against the updated schema. `target_resolution` is an
    optional key on `funnelAnswer`, present only when retrieval resolved the
    subject.
22. **Locate adds `file`, `framework`, and `gap` result kinds, not `journey`.**
    A journey document duplicates a route document's paths, and path
    enumeration already hangs off route/event results. `--kind journey` is
    rejected with the supported-kind list.
23. **Retrieval evidence policy.** Retrieval never invents evidence rows.
    Route/event hits keep the producing analyzer (`journey_graph` /
    `event_graph`) and method (`route_definition`, `event_capture:<detector>`);
    `document_builder` is reserved for `file_document`,
    `framework_detection`, and `gap_record`. A location-less gap may carry
    `evidence: []`; its `data` still names the message and (when known) source.
    Retrieval ranks live in `data.match` and `answer.target_resolution`.
24. **`filters.min_relevance` has an exact retrieval shape.**
    `{kind: {vector: float|null, lexical: float}}`, or a plain number when
    `--min-relevance` overrides every kind. `vector` is `null` when the backend
    is lexical-only. Exact-target funnels keep `null`.
25. **`projects[].document_count` / `documents_truncated` are locate-only.**
    Funnel project blocks never carry them (drift guard).
26. **Absence has three more words, and they are not interchangeable.**
    `no_results` requires a complete document space **and** vectors;
    `no_results_incomplete` is used otherwise; `semantic_search_limited` says
    the search was lexical-only. `index_truncated` reports the per-project
    document cap. None of these may accompany `target_not_found*`.
27. **Ambiguity is per project and uncapped.** `ambiguous_target.candidates`
    lists every gated candidate id for that project, matching Wave 2's complete
    candidate set. A kind hint that finds no candidate of that kind emits
    `kind_hint_unmet` and does not answer with the other kind.
28. **Locate attaches funnels at `scope="default"` by default.**
    `--scope all_entries` still works, but locate trades path breadth for
    latency; exact funnels keep `all_entries` as their default.
29. **Ordering.** `sort_results` uses score desc only when any result has a
    score; the tie-break keeps `project_root` (kind, project, title, id).
    Display values are rounded to 4 dp; the gate uses unrounded values.
30. **`semantic_search` is reported per call site, never by a default.**
    `capability_rows` requires the pair. Exact funnels: `skipped` /
    `"no retrieval for an exact target"` in every environment (installed extras
    do not change a pinned route answer). Unavailable intents: `skipped` /
    `"no retrieval for this intent"`. Locate and retrieval-resolved funnels:
    `used` (and required for funnels); lexical-only locate uses
    `"lexical-only: model2vec not installed"`. `unavailable` is reserved for
    `--require-vectors` without the extra, which exits 1 and therefore produces
    no envelope.
31. **Char n-gram TF-IDF, not BM25.** The platform plan says "BM25"; the
    acceptance set includes typos (`chekout`), where character n-grams are the
    mechanism that works. Lexical and vector scores have separate threshold
    tables because they are different scales; the gate is
    `vector >= vector[kind] OR lexical >= lexical[kind]`.
32. **Route tokens are terminal.** A `/path` token that misses is
    `target_not_found` (a proof under the exact ladder) and never falls through
    to retrieval. Retrieval is for free text only.

## Wave 3.5 deviations (real-repo navigation hardening)

33. **`anchor` joins the nav-edge vocabulary.** JSX `<a href="/x">` and
    `href="#/x"` produce `kind="anchor"` edges, `from_path=None` (shared chrome),
    `confidence=HIGH` for a literal. The evidence method regex gained `anchor`;
    this is additive and old documents still validate.
34. **Nav config and param-matched edges are shared chrome, `MEDIUM`.**
    `{label, to}` records inside arrays (including objects nested inside an
    array element, such as `AGENTS[i].parent`) produce `nav_config` edges.
    Concrete literals that match a `$param` route are rewritten to the pattern
    (`/agent/helix_orchestrator` → `/agent/$agentId`) at `MEDIUM`. No route
    attribution is invented.
35. **File admission requires token evidence, in addition to the numeric
    threshold.** A `file` result is admissible only if the query shares a token
    with `Document.text` (exact, or a typo-level fuzzy match). A long prefix
    (`marketing` vs `market`) is not evidence. This applies to both lexical and
    vector file hits. `filters.min_relevance` still reports the numeric gate;
    a numeric `--min-relevance` override bypasses the token guard. This is a
    deliberate deviation from "the envelope reproduces its gate exactly".
36. **`--journey` output can grow on real TanStack apps.** Config arrays,
    anchors, and param matching add edges/ends; the `--journey` schema is
    unchanged. Goldens only change if a fixture contains those patterns (the
    Wave 3.5 fixture is deliberately outside `FIXTURES`).
37. **Absence wording carries the gap count.** `no_inbound_edges` messages now
    add `; this project has N extraction gap(s) (see gaps)`. The `kind` is
    unchanged, so absence semantics stay honest.
38. **Semantic retrieval is provisioned, not optional.** `model2vec` ships in the
    base install, so `backend` is `model2vec+lexical` whenever the model loads;
    `lexical` now means a *degraded* run, not the default. The
    `capabilities[semantic_search].reason` names the cause
    (`model weights unavailable`, `vectors disabled (--no-vectors)`,
    `model2vec not installed`) and `semantic_search_limited` reports the limit.
    `--require-vectors` turns any fallback into an error; `--warmup` provisions
    the pinned weights explicitly. The `backend` vocabulary is unchanged, so
    `schema_version` stays `"1"`.

## Forward-binding rules for later waves

- Any result kind that carries a project root must use `project_root_for()`
  (`"."` for the scan root), never `FrameworkDetection.root`'s `scan_root.name`
  fallback.
- New result kinds extend `counts` and `unresolved[].kind`; they do not add a
  second envelope shape.
- Every event result must reuse `pathObject` for paths and `test_query_event.py`
  asserts an event's funnel equals the same route's funnel. Do not introduce an
  event-specific path shape.
- Linking must return *all* candidates (a shared layout links to all of its
  routes). A single owning route is only correct when the evidence proves it.
- `score` / `relevance` become non-null in Wave 3; ordering then puts `score`
  first, as semantic-plan §9.5 specifies.
