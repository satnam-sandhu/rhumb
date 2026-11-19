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

| Field | Values in Wave 1 |
|---|---|
| `backend` | `journey_graph` (later: `lexical`, `model2vec+lexical`) |
| `intent` | `funnel` (recognised but unavailable: `locate`, `architecture`, `impact`, `runtime`) |
| `capabilities[].status` | `used`, `skipped`, `unavailable`, `failed` |
| `capabilities[].id` | `journey_graph`, `event_graph`, `semantic_search`, `code_graph`, `runtime_validation` |
| `unresolved[].kind` | `target_not_found`, `ambiguous_target`, `no_inbound_edges`, `entries_truncated`, `enumeration_truncated`, `no_path_within_max_depth`, `no_path_in_graph`, `missing_edge_evidence`, `framework_not_registered`, `capability` |
| `evidence[].analyzer` | `journey_graph` |
| `evidence[].method` | `route_definition`, `nav_edge:link`, `nav_edge:navigate`, `nav_edge:nav_config`, `nav_edge:redirect`, `nav_edge:filesystem` |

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
3. **No `score`-desc ordering yet.** `score` and `relevance` are `null` until
   retrieval lands (Wave 3); results sort by `(kind, project_root, title, id)`.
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

## Forward-binding rules for later waves

- Any result kind that carries a project root must use `project_root_for()`
  (`"."` for the scan root), never `FrameworkDetection.root`'s `scan_root.name`
  fallback.
- New result kinds extend `counts` and `unresolved[].kind`; they do not add a
  second envelope shape.
- `score` / `relevance` become non-null in Wave 3; ordering then puts `score`
  first, as semantic-plan §9.5 specifies.
