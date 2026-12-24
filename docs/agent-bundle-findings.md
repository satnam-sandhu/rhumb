# Agent bundle — OSS audit findings and future work

**Recorded:** 2026-12-24
**Scope:** `rhumb <repo> --agent-bundle <dir>` (`rhumb.agent.v1`) tested against
local apps and large open-source repositories.

## Audit corpus

| Repo | Size | Frameworks detected | Routes | Chunks (default caps) | Notes |
| --- | ---: | --- | ---: | ---: | --- |
| `cal.com` (`ae027bb`) | 346 MB | 4 Next apps | 97 | 4,000 | 23 events; full run = 19,355 chunks |
| `formbricks` | 303 MB | Next + 2 Vite (unregistered) | 98 | 4,000 | 15 events |
| `novu` | 499 MB | React Router + 4 Next | 63 | 4,000 | placeholder routes collapsed |
| `documenso` | 159 MB | Vite + Next + React Router | 2 | 4,000 | main app uses RR v7 file routes |
| `supabase` | 1.5 GB | many Next/Vite | 491 | 4,000 | 5,354 mappings |
| local: `helix/dashboard`, `nitrostudio`, `settle`, `auto-ontology`, `examples/events-shop` | — | TanStack / Next / Expo / Next | 20–56 | 895–4,000 | all validated |

Every emitted bundle passed an independent audit of file counts, SHA-256 hashes,
`bundle_id`, route/journey/chunk ordering, unique route IDs, chunk content
hashes, embedding count/dimension/unit-norm, route-ID references, and metadata
absolute-path checks.

## Bugs found and fixed during the audit

- **Symlink escape crash** — symlinked source files pointing outside the repo
  crashed handler/flag scanners. `framework.iter_files()` now skips symlinks
  whose target leaves the scan root; scanners guard project-relative resolution.
- **Duplicate route IDs** — low-confidence placeholder routes collapsing to `/`
  (notably novu) produced duplicate `route_id` keys. The bundle now collapses to
  the strongest deterministic candidate, warns, emits an audit `gap` per
  dropped candidate, and validation rejects duplicate/unsorted routes.
- **Default-export symbols** — `const Page = ...; export default Page;` and
  named exports preceding `export default function Page` produced `null` or the
  wrong route symbol. Default exports now win over named exports.
- **Oversized source lines** — a single long string line (common in Tailwind
  class lists) previously caused the whole file to be skipped. It is now
  emitted as its own one-line chunk with a precise manifest warning.
- **Generated directories** — `generated/`, `__generated__/`, and `*.gen.*` are
  excluded from chunk candidates.
- **Silent unregistered frameworks** — detected Vite/React packages with no
  extractor now produce a manifest warning:
  `framework not registered: <root> (vite-react)`.

## Open findings / future work

1. **React Router v7 file-based routes** — `documenso`'s main app lives in
   `apps/remix` and uses React Router v7 file routes; the current React Router
   extractor only handles config-object routes, so only docs routes were
   emitted. Needs a file-route extractor (or conversion to config routes).
2. **Unregistered `vite-react` projects** — detected projects without an
   extractor emit zero routes. Either add a first-class plugin or define an
   explicit unsupported-framework contract for consumers.
3. **Dynamic route path expressions** — `path: ROUTES.X` / `buildRoute(...)`
   expressions resolve to low-confidence placeholder `/` routes (novu). The
   bundle collapses duplicates safely today; resolving same-file/imported
   constants and helper calls in the React Router extractor would restore real
   paths and reduce gaps.
4. **Analytics wrappers/hooks** — large apps often wrap PostHog/Segment behind
   app hooks (`useTelemetry`, `useSegment`, context providers), so the
   import-gated detectors found few/no events or flags in cal.com, formbricks,
   and novu. Future work: wrapper/callee configuration for the bundle (mirroring
   `--event-call`) or detecting thin SDK wrapper modules.
5. **Feature-flag SDK coverage** — cal.com/formbricks/novu/supabase had zero
   `feature_flag` rows despite flag usage through app hooks/contexts. Extend the
   detector table and add wrapper-aware resolution.
6. **Oversized single-line embeddings** — long lines are preserved exactly and
   flagged, but the model still sees a truncated copy for that line's vector.
   Future: token-bounded sub-line splitting (requires a chunk contract update)
   or minified-file exclusion.
7. **Default caps on huge repos** — `max_files=3000` / `max_chunks=4000` truncate
   cal.com, formbricks, novu, and supabase by default. Consumers must read
   `limits.truncated_*`; future work could add per-project budgets or raise
   defaults after measuring bundle size/latency.
8. **Nested monorepo boundaries** — when a root package and nested packages are
   both detected, the root extractor can scan nested app files and attribute
   duplicate route paths to both project roots. Bundle scoping should respect
   the deepest detected project root.
9. **`missing_candidate` event rows** — the contract allows
   `event_capture.status = "missing_candidate"` when expected events are
   supplied, but there is no expected-events input/CLI yet.
10. **Handler precision** — handler candidates remain heuristics (JSX
    press/click/submit, effects, Next route handlers, nav edges); expectation
    management and further coverage (custom pressables, form libraries) remain.
11. **Source literals with absolute-path examples** — exact `chunk_text`
    intentionally preserves literal strings such as `/Users/me/...` from tests
    and fixtures. Metadata/manifest paths never contain filesystem-absolute
    paths.

## How to re-run the audit

```bash
uv run pytest -q tests/test_agent_bundle.py
uv run rhumb <repo> --agent-bundle /tmp/bundle --max-files 10000 --max-chunks 30000
```

The test suite covers the edge cases above with inline fixtures; OSS repos are
not checked in.
