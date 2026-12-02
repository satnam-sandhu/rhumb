"""Shared router-graph engine for declarative Python web frameworks.

FastAPI and Flask differ in constructor names and include verbs, not in shape:
apps own routers, routers own routes, and routers are mounted with a prefix. One
engine keeps prefix composition and gap semantics identical for both, so a path
is built in exactly one place.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Sequence

from rhumb.endpoints.paths import canonical_path, join_paths, normalize_methods
from rhumb.endpoints.python_source import (
    Binding,
    ModuleIndex,
    ObjectRef,
    build_module_index,
    constructor_name,
    import_bindings,
    keyword_call,
    module_body,
    parse_python,
    resolve_object,
    string_literal,
)
from rhumb.endpoints.types import EndpointGap, EndpointGraph, EndpointNode
from rhumb.journeys.types import Confidence

_HTTP_VERBS = frozenset({"get", "post", "put", "delete", "patch", "head", "options"})


@dataclass(frozen=True)
class WebConfig:
    name: str
    app_constructors: frozenset[str]
    router_constructors: frozenset[str]
    include_attrs: frozenset[str]
    prefix_kwargs: tuple[str, ...]
    route_decorator: str
    default_route_methods: tuple[str, ...]
    add_route_attrs: frozenset[str]
    add_route_handler_index: int


FASTAPI = WebConfig(
    name="fastapi",
    app_constructors=frozenset({"FastAPI"}),
    router_constructors=frozenset({"APIRouter"}),
    include_attrs=frozenset({"include_router"}),
    prefix_kwargs=("prefix",),
    route_decorator="api_route",
    # `api_route` must name its methods; missing means we cannot claim a verb.
    default_route_methods=(),
    add_route_attrs=frozenset({"add_api_route"}),
    add_route_handler_index=1,
)

FLASK = WebConfig(
    name="flask",
    app_constructors=frozenset({"Flask"}),
    router_constructors=frozenset({"Blueprint"}),
    include_attrs=frozenset({"register_blueprint"}),
    prefix_kwargs=("url_prefix",),
    route_decorator="route",
    default_route_methods=("GET",),
    add_route_attrs=frozenset({"add_url_rule"}),
    add_route_handler_index=2,
)


@dataclass(frozen=True)
class _GapSpec:
    message: str
    line: int


@dataclass(frozen=True)
class _VarDef:
    name: str
    kind: str  # app | router
    prefix: str
    line: int


@dataclass(frozen=True)
class _RouteDef:
    router: ObjectRef
    methods: tuple[str, ...]
    path: str
    handler: str
    line: int


@dataclass(frozen=True)
class _IncludeDef:
    parent: ObjectRef
    child: ObjectRef | None
    prefix: str
    line: int
    raw: str


@dataclass
class _ModuleInfo:
    module: str
    path: Path
    vars: dict[str, _VarDef] = field(default_factory=dict)
    routes: list[_RouteDef] = field(default_factory=list)
    includes: list[_IncludeDef] = field(default_factory=list)
    gaps: list[_GapSpec] = field(default_factory=list)


@dataclass
class _Object:
    ref: ObjectRef
    kind: str
    prefix: str
    module: str
    path: Path
    line: int
    routes: list[_RouteDef] = field(default_factory=list)
    includes: list[_IncludeDef] = field(default_factory=list)


class WebEndpoints:
    """Extractor for one declarative framework (FastAPI or Flask)."""

    def __init__(self, config: WebConfig) -> None:
        self.config = config
        self.framework = config.name

    # -- public -------------------------------------------------------------

    def extract(self, project_dir: Path, files: Sequence[Path]) -> EndpointGraph:
        project_dir = project_dir.resolve()
        index = build_module_index(project_dir, files)
        modules = [
            _analyze(path, index, self.config, project_dir)
            for path in sorted(files)
        ]
        objects: dict[ObjectRef, _Object] = {}
        for info in modules:
            for name, var in info.vars.items():
                ref = ObjectRef(info.module, name)
                objects.setdefault(
                    ref,
                    _Object(
                        ref=ref,
                        kind=var.kind,
                        prefix=var.prefix,
                        module=info.module,
                        path=info.path,
                        line=var.line,
                    ),
                )

        gaps: list[EndpointGap] = []
        for info in modules:
            for spec in info.gaps:
                gaps.append(_gap(spec, info.path, project_dir))
            for route in info.routes:
                target = objects.get(route.router)
                if target is None:
                    gaps.append(
                        _gap(
                            _GapSpec(
                                f"route attaches to unknown router "
                                f"'{_ref_text(route.router)}'; path is not mounted",
                                route.line,
                            ),
                            info.path,
                            project_dir,
                        )
                    )
                    continue
                target.routes.append(route)
            for include in info.includes:
                parent = objects.get(include.parent)
                if parent is None:
                    gaps.append(
                        _gap(
                            _GapSpec(
                                f"include call on unknown router "
                                f"'{_ref_text(include.parent)}'",
                                include.line,
                            ),
                            info.path,
                            project_dir,
                        )
                    )
                    continue
                parent.includes.append(include)

        endpoints: dict[tuple, EndpointNode] = {}
        roots = [obj for obj in objects.values() if obj.kind == "app"]
        reached: set[ObjectRef] = set()
        for root in roots:
            self._walk(
                root.ref,
                "",
                objects,
                reached,
                endpoints,
                gaps,
                project_dir,
                stack=(),
            )

        parents = {
            include.child
            for obj in objects.values()
            for include in obj.includes
            if include.child is not None
        }
        for obj in objects.values():
            if obj.kind != "router" or obj.ref in parents or obj.ref in reached:
                continue
            gaps.append(
                _gap(
                    _GapSpec(
                        f"router '{_ref_text(obj.ref)}' is never mounted; "
                        "paths use its local prefix only",
                        obj.line,
                    ),
                    obj.path,
                    project_dir,
                )
            )
            self._walk(
                obj.ref,
                "",
                objects,
                reached,
                endpoints,
                gaps,
                project_dir,
                stack=(),
                unmounted=True,
            )

        if not objects and any(info.routes for info in modules):
            first = next(info for info in modules if info.routes)
            gaps.append(
                _gap(
                    _GapSpec(
                        "no app/router assignment found at module level; "
                        "routes created inside functions are not extracted",
                        first.routes[0].line,
                    ),
                    first.path,
                    project_dir,
                )
            )

        ordered = sorted(
            endpoints.values(),
            key=lambda node: (node.path, node.methods, node.handler or "", node.source_file, node.source_line),
        )
        return EndpointGraph(
            framework=self.framework,
            project_root=project_dir,
            endpoints=tuple(ordered),
            gaps=tuple(sorted(gaps, key=lambda gap: (gap.source_file or "", gap.source_line or 0, gap.message))),
            meta={
                "files_scanned": len(modules),
                "apps": len(roots),
                "routers": sum(1 for obj in objects.values() if obj.kind == "router"),
            },
        )

    # -- mounting -----------------------------------------------------------

    def _walk(
        self,
        ref: ObjectRef,
        acc_prefix: str,
        objects: dict[ObjectRef, _Object],
        reached: set[ObjectRef],
        endpoints: dict[tuple, EndpointNode],
        gaps: list[EndpointGap],
        project_dir: Path,
        *,
        stack: tuple[ObjectRef, ...],
        unmounted: bool = False,
    ) -> None:
        if ref in stack:
            obj = objects[ref]
            gaps.append(
                _gap(
                    _GapSpec(
                        f"include cycle through '{_ref_text(ref)}'",
                        obj.line,
                    ),
                    obj.path,
                    project_dir,
                )
            )
            return
        obj = objects.get(ref)
        if obj is None:
            return
        reached.add(ref)
        effective = join_paths(acc_prefix, obj.prefix)
        confidence = Confidence.MEDIUM if unmounted else Confidence.HIGH
        for route in obj.routes:
            node = EndpointNode(
                methods=route.methods,
                path=canonical_path(join_paths(effective, route.path)),
                handler=route.handler,
                framework=self.framework,
                source_file=_relative(obj.path, project_dir),
                source_line=route.line,
                confidence=confidence,
            )
            endpoints.setdefault(_endpoint_key(node), node)
        for include in obj.includes:
            if include.child is None:
                continue
            if include.child not in objects:
                gaps.append(
                    _gap(
                        _GapSpec(
                            f"include of unknown object '{include.raw}'",
                            include.line,
                        ),
                        obj.path,
                        project_dir,
                    )
                )
                continue
            self._walk(
                include.child,
                join_paths(effective, include.prefix),
                objects,
                reached,
                endpoints,
                gaps,
                project_dir,
                stack=stack + (ref,),
                unmounted=unmounted,
            )


def _endpoint_key(node: EndpointNode) -> tuple:
    return (
        node.methods,
        node.path,
        node.handler or "",
        node.source_file,
        node.source_line,
    )


def _ref_text(ref: ObjectRef) -> str:
    return f"{ref.module}.{ref.name}" if ref.module else ref.name


def _relative(path: Path, project_dir: Path) -> str:
    try:
        return path.resolve().relative_to(project_dir).as_posix()
    except ValueError:
        return path.name


def _gap(spec: _GapSpec, path: Path, project_dir: Path) -> EndpointGap:
    return EndpointGap(
        message=spec.message,
        source_file=_relative(path, project_dir),
        source_line=spec.line or None,
    )


# -- AST analysis ------------------------------------------------------------


def _analyze(path: Path, index: ModuleIndex, config: WebConfig, project_dir: Path) -> _ModuleInfo:
    resolved = path.resolve()
    module = index.module_for(resolved)
    info = _ModuleInfo(module=module, path=resolved)
    result = parse_python(resolved)
    if not result.ok or result.tree is None:
        info.gaps.append(_GapSpec(f"python parse failed: {result.detail}", 0))
        return info

    tree = result.tree
    bindings = import_bindings(index, resolved, tree)

    for node in module_body(tree):
        for name, value, line in _assignments(node):
            var = _var_from_call(name, value, line, bindings, config, info)
            if var is not None:
                info.vars.setdefault(name, var)

    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for decorator in node.decorator_list:
                _route_from_decorator(
                    decorator, node.name, bindings, module, index, config, info
                )
        elif isinstance(node, ast.Call):
            _include_from_call(node, bindings, module, index, config, info)
            _added_route_from_call(node, bindings, module, index, config, info)
    return info


def _assignments(node: ast.stmt) -> Iterable[tuple[str, ast.expr, int]]:
    if isinstance(node, ast.Assign):
        for target in node.targets:
            if isinstance(target, ast.Name):
                yield target.id, node.value, node.lineno
    elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
        if node.value is not None:
            yield node.target.id, node.value, node.lineno


def _var_from_call(
    name: str,
    value: ast.expr,
    line: int,
    bindings: dict[str, Binding],
    config: WebConfig,
    info: _ModuleInfo,
) -> _VarDef | None:
    if not isinstance(value, ast.Call):
        return None
    constructor = constructor_name(value.func, bindings)
    if constructor in config.app_constructors:
        return _VarDef(name=name, kind="app", prefix="", line=line)
    if constructor in config.router_constructors:
        prefix_node = keyword_call(value, *config.prefix_kwargs)
        prefix = string_literal(prefix_node) if prefix_node is not None else ""
        if prefix_node is not None and prefix is None:
            info.gaps.append(
                _GapSpec(
                    f"prefix for '{name}' is not a string literal; "
                    "routes use no prefix",
                    line,
                )
            )
            prefix = ""
        return _VarDef(name=name, kind="router", prefix=prefix or "", line=line)
    return None


def _route_from_decorator(
    decorator: ast.AST,
    handler: str,
    bindings: dict[str, Binding],
    module: str,
    index: ModuleIndex,
    config: WebConfig,
    info: _ModuleInfo,
) -> None:
    if not isinstance(decorator, ast.Call):
        return
    func = decorator.func
    if not isinstance(func, ast.Attribute):
        return
    attr = func.attr
    if attr not in _HTTP_VERBS and attr != config.route_decorator:
        return
    router = resolve_object(func.value, module=module, bindings=bindings, index=index)
    if router is None:
        info.gaps.append(
            _GapSpec(
                f"@...{attr} target is not a resolvable router",
                decorator.lineno,
            )
        )
        return
    path = string_literal(decorator.args[0]) if decorator.args else None
    if path is None:
        info.gaps.append(
            _GapSpec(
                f"route path on @...{attr} is not a string literal",
                decorator.lineno,
            )
        )
        return
    if attr in _HTTP_VERBS:
        methods = (attr.upper(),)
    else:
        methods, method_gap = _methods_from_keyword(decorator, config)
        if method_gap:
            info.gaps.append(_GapSpec(method_gap, decorator.lineno))
            if not config.default_route_methods:
                methods = ()
    info.routes.append(
        _RouteDef(
            router=router,
            methods=normalize_methods(methods),
            path=path,
            handler=handler,
            line=decorator.lineno,
        )
    )


def _methods_from_keyword(call: ast.Call, config: WebConfig) -> tuple[tuple[str, ...], str | None]:
    node = keyword_call(call, "methods")
    if node is None:
        if config.default_route_methods:
            return config.default_route_methods, None
        return (), f"{config.route_decorator} has no methods= list; verb unknown"
    if isinstance(node, (ast.List, ast.Tuple)):
        values: list[str] = []
        for element in node.elts:
            literal = string_literal(element)
            if literal is None:
                return (), "methods= contains a non-literal value; verb unknown"
            values.append(literal)
        return tuple(values), None
    return (), "methods= is not a literal list; verb unknown"


def _include_from_call(
    node: ast.Call,
    bindings: dict[str, Binding],
    module: str,
    index: ModuleIndex,
    config: WebConfig,
    info: _ModuleInfo,
) -> None:
    func = node.func
    if not isinstance(func, ast.Attribute) or func.attr not in config.include_attrs:
        return
    parent = resolve_object(func.value, module=module, bindings=bindings, index=index)
    if parent is None:
        info.gaps.append(
            _GapSpec(f"{func.attr} target is not a resolvable router", node.lineno)
        )
        return
    child = None
    if node.args:
        child = resolve_object(node.args[0], module=module, bindings=bindings, index=index)
        if child is None:
            info.gaps.append(
                _GapSpec(
                    f"could not resolve the router passed to {func.attr}",
                    node.lineno,
                )
            )
    prefix_node = keyword_call(node, *config.prefix_kwargs)
    prefix = ""
    if prefix_node is not None:
        literal = string_literal(prefix_node)
        if literal is None:
            info.gaps.append(
                _GapSpec(
                    f"mount prefix for {func.attr} is not a string literal; "
                    "routes use the parent prefix only",
                    node.lineno,
                )
            )
        else:
            prefix = literal
    raw = ast.unparse(node.args[0]) if node.args else "<missing>"
    info.includes.append(
        _IncludeDef(
            parent=parent,
            child=child,
            prefix=prefix,
            line=node.lineno,
            raw=raw,
        )
    )


def _added_route_from_call(
    node: ast.Call,
    bindings: dict[str, Binding],
    module: str,
    index: ModuleIndex,
    config: WebConfig,
    info: _ModuleInfo,
) -> None:
    func = node.func
    if not isinstance(func, ast.Attribute) or func.attr not in config.add_route_attrs:
        return
    router = resolve_object(func.value, module=module, bindings=bindings, index=index)
    if router is None:
        info.gaps.append(
            _GapSpec(f"{func.attr} target is not a resolvable router", node.lineno)
        )
        return
    path = string_literal(node.args[0]) if node.args else None
    if path is None:
        info.gaps.append(
            _GapSpec(f"{func.attr} path is not a string literal", node.lineno)
        )
        return
    methods, method_gap = _methods_from_keyword(node, config)
    if method_gap:
        info.gaps.append(_GapSpec(method_gap, node.lineno))
    handler: str | None = None
    if len(node.args) > config.add_route_handler_index:
        handler_expr = node.args[config.add_route_handler_index]
        handler = ast.unparse(handler_expr)
    info.routes.append(
        _RouteDef(
            router=router,
            methods=normalize_methods(methods),
            path=path,
            handler=handler,
            line=node.lineno,
        )
    )


class FastAPIEndpoints(WebEndpoints):
    def __init__(self) -> None:
        super().__init__(FASTAPI)


class FlaskEndpoints(WebEndpoints):
    def __init__(self) -> None:
        super().__init__(FLASK)
