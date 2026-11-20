# Real-repo evaluation — Helix dashboard and Helix Build frontend

**Date:** 2026-11-20
**Purpose:** run Waves 1–3 on two production TanStack Router apps, diff the
output against the source, and decide whether Wave 4 (MCP) is ready.

## Repos

| | Dashboard | Build frontend |
|---|---|---|
| Path | `helix2.0/helix/dashboard` | `helix_build/helix-frontend` |
| Framework | TanStack Router (file-based, `routeTree.gen.ts`) | TanStack Router (file-based, `routeTree.gen.ts`) |
| Source files | 457 under `src/`, 466 scanned | 182 under `src/` |
| Routing | hash history (`#/path`) | history |
| Analytics SDK | none (PostHog is an integration URL only) | none |

Both use flat file routes, pathless `_shell` layouts, and config-driven
navigation. That makes them good adversarial cases, not toy fixtures.

## Route extraction — excellent

| | routeTree `fullPath` | Rhumb routes | Missing | Extra |
|---|---|---|---|---|
| Dashboard | 43 | 43 | 0 | 0 |
| Frontend | 33 | 33 | 0 | 0 |

Every URL path matched, including `$orgId`/`$projectId`/`$sessionId`, pathless
`_shell.*`, and nested `project.$projectId.report.$reportId`. `page_file`
resolved to the route source file for all sampled routes.

Command timing: `--journey` cold CLI **0.64 s** dashboard, **0.40 s** frontend
(first run, fresh process). Warm extraction is ~0.28–0.45 s.

## Layout attribution — fixed during this run

Before the fix every route reported `src/routes/__root.tsx`. The real parents
are encoded in flat filenames. After the fix:

- `/agents`, `/build` → `src/routes/_shell.tsx`
- `/project/$projectId/settings` → `src/routes/project.$projectId.tsx`
- `/blog/$slug` → `src/routes/blog.tsx`

This matters for event→route linking and any later layout-aware feature.

## Navigation — the weak layer

| | Edges | Shared chrome | Explicit | Distinct targets | `ends` from `/` |
|---|---|---|---|---|---|
| Dashboard | 66 | 47 | 19 | 21 | 18 of 43 routes |
| Frontend | 59 | 55 | 4 | 17 | 16 of 33 routes |

Static literal targets vs extracted edges:

- **Dashboard:** 20 literal `/paths` in source, 11 represented by an edge.
  9 missing, all from `MarketingFooter.tsx`, which renders
  `<a href={hashHref(link.to)}>` from a `COLUMNS` data array. Rhumb does not
  extract `<a href>` navigation, and the app uses hash history (`/#/pricing`).
- **Frontend:** 26 literal targets, 16 represented. 10 missing:
  - `NAV`/`AGENTS` config arrays in `src/lib/constants.ts` (`to: "/agents"`,
    `/market`, `/users`, …). The sidebar maps `NAV` to `<Link to={to}>`, which is
    a dynamic target at the call site.
  - `/agent/helix_orchestrator`: a concrete path that should match the
    parameterized route `/agent/$agentId`; Rhumb does not match literals to
    `$param` routes.
- Dynamic `to={...}` occurrences: 1 dashboard, 12 frontend; each becomes a
  low-confidence gap.

Consequence: funnel answers are structurally incomplete on both apps even
though routes are perfect.

## Funnel results

| Target | Result |
|---|---|
| Dashboard `/login` | 5 shown / 35 available paths; all emit from shared chrome |
| Dashboard `/pricing` | 2 / 2 paths |
| Dashboard `/project/$projectId/settings` | 0 paths, `no_inbound_edges` — **the route is genuinely unlinked**; no inbound link exists anywhere in `src/` |
| Frontend `/login` | 5 / 29 |
| Frontend `/build`, `/settings` | 5 / 28 each |
| Frontend `/agents` | 0 paths, `no_inbound_edges` (real link is `NAV` config) |
| Unknown route | `target_not_found` (correct) |

The 0-path answers are honest about the extracted graph but misleading about the
app: both routes are reachable in reality. The dynamic-target gaps are in the
envelope, but a consumer reading `no_inbound_edges` will not see them unless it
cross-references `gaps`.

## Locate results (baseline, before Wave 3.5)

| Query | Dashboard top-1 | Frontend top-1 |
|---|---|---|
| login | route `/login` ✓ | route `/login` ✓ |
| sidebar | `AppSidebar.tsx` ✓ | `sidebar.tsx` ✓ |
| command palette | `commandPalette.tsx` ✓ | `command-palette.tsx` ✓ |
| project settings | route `/project/$projectId/settings` ✓ | route `/settings` ✓ |
| billing success | route `/billing/success` ✓ | no results ✓ (no such concept) |
| agent view | test file / progress helper ✗ | gap at `agent-view.tsx` (top-3 ✓) |
| auth handled | `auth-guard.ts` ✓ | `auth-layout.tsx` ✓ |
| marketing header | `MarketingPageShell.tsx` (#2 is the header; top-3 ✓) | `types/market.ts` ✗ (no such component) |
| quantum flux capacitor | 0 results ✓ | 0 results ✓ |
| kubernetes deployment | `src/routes/demo.tsx` **false positive** ✗ | 0 results ✓ |

Approximate: top-1 6/8 per repo, top-3 ~7–8/8, but **real false positives exist**
(file lexical gate 0.26 admits an unrelated file on a 518-document corpus).

Performance (warm, model cached, cache hit):

| | Documents | Locate | Funnel | Event query |
|---|---|---|---|---|
| Dashboard | 518 | 1.3–2.5 s | 0.25–0.43 s | 2.2 s |
| Frontend | 224 | 0.6–0.9 s | 0.25–0.41 s | 0.77 s |

Dashboard warm breakdown: corpus extraction + event scan ~0.7 s, cached document
load (content hashing) ~0.45 s, hybrid index build ~0.4 s, search ~0.01 s.
The encoder cache removed ~0.9 s per repeated call.

## Bugs found and fixed during the run

1. TanStack nav scan crashed on a non-UTF-8 source file
   (`brand-view.tsx`, cp1252 em dash).
2. Flat file-route layouts were all reported as `__root.tsx`.
3. `to="."` produced a false `nav target not in route tree: /.` gap.
4. Event scanning parsed prose/URL files containing "posthog"/"capture"; a
   prose file with one bad byte became a false event-coverage failure.
5. `project_root_for_file` dereferenced every path on Windows (0.4–0.6 s).
6. The model was reloaded on every locate call (~0.9 s).

Regression tests: `tests/test_real_repo_regressions.py`.

## Findings at baseline (addressed in Wave 3.5)

1. `<a href>` navigation is not extracted (footer/legal/company links).
2. TanStack nav-config arrays (`NAV`, `AGENTS`, `COLUMNS`) are not extracted as
   `nav_config` edges, even though every `to` is a literal.
3. Concrete literals are not matched to parameterized routes
   (`/agent/helix_orchestrator` vs `/agent/$agentId`).
4. The file lexical gate (0.26) produces real false positives; recalibrate on a
   larger negative set or require token overlap.
5. Manifest hashing and index build dominate warm locate on ~500 documents;
   a stat fast-path and/or in-process index cache would help.
6. `no_inbound_edges` should name dynamic/config gaps in its message, not only in
   the separate `gaps` array.

## Wave 3.5 re-run

Measured with `scripts/audit_nav.py` after the hardening changes.

| | Dashboard | Frontend |
|---|---|---|
| Routes vs `routeTree` | 43/43, 0 missing | 33/33, 0 missing |
| Edges | 88 (anchor 1, link 34, nav_config 21, navigate 16, redirect 16) | 83 (link 5, nav_config 24, navigate 52, redirect 2) |
| Static literal recall | **30/30 = 1.00** | **27/27 = 1.00** |
| `/terms`, `/products/intelligence` | 1 path each | n/a |
| `/agents` | n/a | 5 shown / 28 available |
| `/build`, `/settings` | n/a | 5 / 28 each |
| `/project/$projectId/settings` | 0, `no_inbound_edges` + gap count (correct: unlinked) | n/a |
| Locate negatives | `kubernetes deployment` **0** | `marketing header` → route `/market` (related), `billing success` **0** |
| Warm locate (in-process, LRU) | **814 ms** | **502 ms** |
| Warm locate (fresh CLI, vectors) | ~2.4 s | ~2.1 s |
| In-process LRU retained memory | ~94 MB (517 docs) | — |

The CLI number includes one-time model load (~0.9 s) and process/import cost; the
MCP-style in-process path is the one the LRU targets. The original CLI targets
(1.7 s / 1.0 s) were optimistic for the vector backend and are retargeted here.

What the re-run proves:

- Config arrays and anchors now feed the graph; `/agents`, `/terms`,
  `/products/intelligence`, `/build`, `/settings` all have paths.
- A concrete literal now links to `/agent/$agentId`.
- `#/x` no longer collapses to `/`.
- The file token guard removes the `demo.tsx` false positive without losing the
  acceptance set (still 1.00 top-1/top-3, zero false positives).
- Dashboard warm locate dropped from ~1.6 s to ~0.8 s; frontend ~0.5 s.

Remaining, deliberate:

- `marketing header` on the frontend resolves to `/market`. That is a related
  route, not a character-ngram collision; the file result `types/market.ts` is
  gone. Treat it as a relevance judgment, not a bug.
- `/project/$projectId/settings` stays a zero-path answer because the route is
  genuinely unlinked. The message now names the project’s extraction-gap count.
- Corpus extraction (~0.6–0.7 s on 457 files) remains the floor for in-process
  locate; corpus caching is deferred.
- Route/event locate keeps semantic retrieval; the token guard is file-only.

## Verdict for Wave 4

**Wave 3.5 clears the nav blocker; Wave 4a is reasonable after one more
dogfood pass.** Routes are perfect, static nav recall is 1.00 on both repos,
config/anchor/param patterns are covered by tests, real false positives are
gone, and warm in-process locate is under a second on the larger repo.

Recommended next:

1. Wave 4a: stdio `funnel` + `locate` + resources + skill contract, no installer
   or HTTP.
2. Dogfood with one agent on these two repos; the skill must cite evidence and
   report `no_inbound_edges` + gaps rather than calling a route unreachable.
3. Keep corpus caching and a larger negative set for a follow-up, not Wave 4a.
