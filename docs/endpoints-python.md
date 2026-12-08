# Python backend endpoints (`--endpoints`)

Static HTTP endpoint extraction for Python backends. No framework is installed,
no app is imported, and no process is started: `ast` parses one file at a time
and `rhumb` builds the graph itself. This keeps the same properties as the
frontend pipeline — offline, deterministic, gap-first.

## Why a separate graph

Journeys are navigation: `RouteNode`s connected by `NavEdge`s, enumerated by
`journeys/paths.py`. Backend routes have no user navigation, so they are a
different graph with different semantics:

- **nodes** are `METHODS /path` plus a handler;
- prefixes come from routers/blueprints and their mount points;
- Django URLconf is a tree of `include()` calls, not a call graph.

Modelling endpoints as `RouteNode`s would let path enumeration make claims it
cannot support, so `endpoints/` never imports `journeys/paths.py`, and
`--endpoints` never touches `--journey` output.

## Pipeline

```
detect_python_projects ──► per-project .py files ──► plugin ──► EndpointGraph ──► JSON
        (manifests)              (deepest root)      (registry)     (types)
```

| Module | Responsibility |
|---|---|
| `endpoints/detect.py` | `pyproject.toml`, `requirements*.txt`, `Pipfile`, `setup.py`, `setup.cfg`; import-scan fallback |
| `endpoints/python_source.py` | the only `ast` entry, import bindings, module index, object resolution |
| `endpoints/paths.py` | the only path normalizer and prefix joiner |
| `endpoints/python_web.py` | one router-graph engine configured for FastAPI and Flask |
| `endpoints/django.py` | URLconf tree walk, `ROOT_URLCONF` handling |
| `endpoints/extract.py` | orchestration + JSON envelope (`{"projects": […]}`) |
| `endpoints/registry.py` | `EXTRACTORS` and `get_endpoint_extractor()` |

FastAPI and Flask share the engine because they share a shape: construct an
app, construct routers with a prefix, attach routes by decorator, mount routers.
Differences live in `WebConfig` (constructor names, include verb, prefix keyword,
verb-decorator defaults).

## Resolution rules

- `@router.get("/x")` → `GET`; `@app.api_route(..., methods=[...])` → every verb.
- Flask `route(..., methods=[...])` defaults to `GET`; verb shortcuts are direct.
- `APIRouter(prefix=…)` and `Blueprint(..., url_prefix=…)` contribute a local
  prefix; `include_router(..., prefix=…)` / `register_blueprint(..., url_prefix=…)`
  contribute a mount prefix. The effective path is the composition of both.
- A router mounted twice emits one endpoint per mount (all candidates, never one
  arbitrarily chosen).
- Django `include("app.urls")` is followed through the module index; `path`,
  `re_path`, and inline `include(([...], "ns"))` are supported.
- `<int:pk>`, `{pk}`, `{pk:int}`, and `(?P<pk>[0-9]+)` all canonicalize to
  `/{pk}`; trailing slashes are dropped except for `/`.

## Confidence and gaps

`high` means every literal was available and the router was mounted. `medium`
means the endpoint was emitted anyway:

- an unmounted router (its local prefix is used, with a gap saying so);
- a Django `re_path` (the canonical path may be an approximation).

Gaps are emitted for: non-literal route paths, non-literal prefixes, unresolved
`include(...)`/`include_router` targets, include cycles, unknown routers, files
that do not parse, unsupported `urlpatterns` entries, and urlconfs unreachable
from `ROOT_URLCONF`. A gap never replaces a guessed endpoint.

## Known limits

- Route factories (`def create_app(): app = FastAPI()`) are not executed; their
  routes are reported as unknown-router gaps. Module-level apps are extracted.
- DRF `include(router.urls)` is reported as a gap; ViewSet expansion is not
  implemented.
- WebSocket routes are not modelled as HTTP endpoints.
- Django methods are unknown at the URL layer, so `methods` is `[]` and the
  handler name is the evidence.
- Client → endpoint linking (frontend `fetch("/api/x")`) is not built yet; the
  canonical path is what a linker will match on.

## Planned coverage

Detection and extraction ship for FastAPI, Flask, and Django. The same `ast`
router engine can absorb the other Python frameworks without a new parser —
Litestar, Sanic, Quart (Flask-compatible), Starlette, Falcon, Pyramid, Tornado,
Django Ninja, and Bottle.

Non-Python backends are not scheduled. They need a language frontend of their
own, which is why they are marked **Exploratory** in the README:
Express/Fastify/NestJS (Node/TS, could reuse `journeys/parse_js.py`), Gin/Echo/
Fiber (Go), Rails (Ruby), Spring Boot (Java/Kotlin), ASP.NET (C#), and Laravel
(PHP).
