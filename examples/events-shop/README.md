# `events-shop` — Wave 2 event-graph example

A small React Router app with analytics captures from PostHog, Segment, and
Firebase. Rhumb reads it statically: **no `npm install`, no build, no browser.**

## What it demonstrates

| File | What it exercises |
|---|---|
| `src/pages/Home.tsx` | named Segment import + imported string constant (`track(CART_CTA)`) |
| `src/pages/Cart.tsx` | imported object property (`posthog.capture(EVENTS.CART_VIEWED)`) |
| `src/pages/Checkout.tsx` | one-hop barrel re-export with an alias, plus Firebase `logEvent(analytics, "…")` |
| `src/pages/SignIn.tsx` | plain string literal |
| `src/layout/AppLayout.tsx` | a capture in a layout → links to **every** route using it |
| `src/pages/Orders.tsx` | a dynamic name (`capture(orderName)`) → reported, never guessed |
| `src/lib/analytics.ts` | a capture in a shared module no route owns → `event_unlinked` |

## Run it

```bash
uv run rhumb examples/events-shop --query "what leads to payment_completed?"
uv run rhumb examples/events-shop --event payment_completed
uv run rhumb examples/events-shop --event layout_viewed --format text
uv run rhumb examples/events-shop --event app_started --fail-on-empty
uv run rhumb examples/events-shop --event app_started -v
```

## Expected shape (trimmed)

```json
{
  "intent": "funnel",
  "answer": {
    "kind": "funnel",
    "subject": {
      "kind": "event",
      "name": "payment_completed",
      "project_root": ".",
      "linked_routes": ["/checkout"]
    },
    "path_count": 1,
    "paths_available": 1,
    "confidence": "high"
  },
  "counts": { "event": 1 },
  "results": [
    {
      "kind": "event",
      "id": "event:.:payment_completed",
      "data": {
        "callee": "posthog.capture",
        "source_file": "src/pages/Checkout.tsx",
        "call_sites": [
          { "source_file": "src/pages/Checkout.tsx", "callee": "posthog.capture", "detector": "posthog" }
        ],
        "links": [{ "route": "/checkout", "method": "page_file", "confidence": "high" }],
        "linked_routes": ["/checkout"],
        "funnels": { "/checkout": [{ "steps": ["/", "/cart", "/checkout"] }] }
      },
      "evidence": [
        { "analyzer": "event_graph", "method": "event_capture:posthog", "confidence": "medium" },
        { "analyzer": "event_graph", "method": "event_link:page_file", "confidence": "high" }
      ]
    }
  ],
  "unresolved": [{ "kind": "event_scan_incomplete" }, { "kind": "event_dynamic_name" }]
}
```

`event_capture` confidence is `medium` because the name arrives through a barrel
re-export; the *link* is `high` because the page file exists on disk. The two
confidences answer different questions on purpose.

## What you should see that is missing

- `--event app_started` → `event_unlinked`, `path_count: 0`, and **no**
  `no_path_*` row: Rhumb did not compute journeys, so it does not claim absence.
- `--event orders_something` → `event_not_found_incomplete`, because
  `src/pages/Orders.tsx` contains a dynamic name, so the name set is incomplete.
- Natural-language synonyms ("user paying") are **Wave 3**; without embeddings
  they are an honest miss, not a guess.
