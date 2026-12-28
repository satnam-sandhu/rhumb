"""Bounded static target evaluation for TanStack navigation.

This is deliberately a small expression evaluator, not a JavaScript runtime.
It resolves the patterns TanStack apps use for route tables and small path
helpers: immutable strings/templates, object maps, computed lookups, finite
branches, and local/imported helper functions. Anything outside that fragment
is an explicit unresolved residual rather than a guess.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from rhumb.journeys.parse_js import (
    JsParseResult,
    extract_import_bindings,
    find_exported_declaration,
    find_exported_initializer,
    find_export_specifier_source,
    node_text,
    parse_js_ts,
    resolve_module_specifier,
    string_literal_value,
)

_MAX_DEPTH = 16
_MAX_ALTERNATIVES = 64
_MAX_NODES = 2000
_HOLE = "${_}"
_WRAPPERS = {
    "parenthesized_expression",
    "as_expression",
    "satisfies_expression",
    "non_null_expression",
}
_FUNCTION_NODES = {
    "function_declaration",
    "function_expression",
    "arrow_function",
}


@dataclass(frozen=True)
class TargetResolution:
    """Finite, statically evidenced targets plus any unresolved residual."""

    paths: tuple[str, ...] = ()
    reasons: tuple[str, ...] = ()
    ambiguous_count: int | None = None

    @property
    def unresolved(self) -> bool:
        return bool(self.reasons)


@dataclass
class _Eval:
    paths: set[str] = field(default_factory=set)
    reasons: set[str] = field(default_factory=set)

    def merge(self, other: "_Eval") -> None:
        self.paths.update(other.paths)
        self.reasons.update(other.reasons)
        if len(self.paths) > _MAX_ALTERNATIVES:
            self.paths = set(sorted(self.paths)[:_MAX_ALTERNATIVES])
            self.reasons.add("budget")


@dataclass(frozen=True)
class _Binding:
    node: Any
    parsed: JsParseResult
    env: dict[str, "_Binding"]


class TargetEvaluator:
    """Evaluate one target expression without executing application code."""

    def __init__(self, project_dir: Path) -> None:
        self.project_dir = Path(project_dir).resolve()
        self._parsed: dict[Path, JsParseResult] = {}
        self._nodes = 0
        self._active: set[tuple[str, int]] = set()

    def resolve(self, expr: Any, parsed: JsParseResult, source_file: str) -> TargetResolution:
        del source_file
        self._nodes = 0
        self._active.clear()
        if not parsed.ok or parsed.root is None or parsed.root.has_error:
            return TargetResolution(reasons=("unsupported",))
        node = _unwrap(expr)
        if node is None:
            return TargetResolution(reasons=("unsupported",))
        if node.type == "object":
            to_node = _object_property_node(node, parsed, "to")
            if to_node is None:
                return TargetResolution(reasons=("unsupported",))
            node = to_node
        result = self._eval(node, parsed, {}, 0)
        paths = tuple(sorted(result.paths))
        reasons = tuple(
            reason
            for reason in (
                "unsupported",
                "budget",
                "runtime",
                "ambiguous",
                "incomplete-routes",
                "source-scope",
            )
            if reason in result.reasons
        )
        return TargetResolution(paths=paths, reasons=reasons)

    # -- expressions -------------------------------------------------------

    def _eval(
        self,
        expr: Any,
        parsed: JsParseResult,
        env: dict[str, _Binding],
        depth: int,
    ) -> _Eval:
        self._nodes += 1
        if self._nodes > _MAX_NODES or depth > _MAX_DEPTH:
            return _Eval(reasons={"budget"})
        node = _unwrap(expr)
        if node is None:
            return _Eval(reasons={"unsupported"})

        kind = node.type
        if kind == "string":
            value = string_literal_value(parsed.source_bytes, node)
            return _Eval(paths={value}) if value is not None else _Eval(reasons={"unsupported"})

        if kind == "template_string":
            return self._eval_template(node, parsed, env, depth + 1)

        if kind == "identifier":
            name = node_text(parsed.source_bytes, node)
            binding = self._lookup(name, parsed, env, depth + 1)
            if binding is None:
                return _Eval(reasons={"runtime"})
            return self._eval_binding(binding, depth + 1)

        if kind == "binary_expression":
            return self._eval_binary(node, parsed, env, depth + 1)

        if kind in {"member_expression", "subscript_expression"}:
            return self._eval_member(node, parsed, env, depth + 1)

        if kind == "call_expression":
            return self._eval_call(node, parsed, env, depth + 1)

        if kind == "ternary_expression":
            alternative = node.child_by_field_name("alternative")
            consequence = node.child_by_field_name("consequence")
            if alternative is None or consequence is None:
                return _Eval(reasons={"unsupported"})
            out = self._eval(consequence, parsed, env, depth + 1)
            out.merge(self._eval(alternative, parsed, env, depth + 1))
            return out

        return _Eval(reasons={"unsupported"})

    def _eval_binding(self, binding: _Binding, depth: int) -> _Eval:
        key = (str(binding.parsed.path), binding.node.start_byte)
        if key in self._active:
            return _Eval(reasons={"budget"})
        self._active.add(key)
        try:
            return self._eval(binding.node, binding.parsed, binding.env, depth)
        finally:
            self._active.discard(key)

    def _eval_template(
        self,
        node: Any,
        parsed: JsParseResult,
        env: dict[str, _Binding],
        depth: int,
    ) -> _Eval:
        parts: list[list[str] | _Eval] = []
        for child in node.children:
            if child.type == "string_fragment":
                parts.append([node_text(parsed.source_bytes, child)])
            elif child.type == "template_substitution":
                inner = next(iter(child.named_children), None)
                if inner is None:
                    return _Eval(reasons={"unsupported"})
                parts.append(self._eval(inner, parsed, env, depth + 1))

        current = [""]
        out = _Eval()
        for part in parts:
            if isinstance(part, list):
                choices = part
            else:
                choices, ok = _string_choices(part)
                if not ok:
                    out.merge(part)
                    return out
                out.reasons.update(part.reasons - {"runtime"})
            current = [left + right for left in current for right in choices]
            if len(current) > _MAX_ALTERNATIVES:
                current = sorted(current)[:_MAX_ALTERNATIVES]
                out.reasons.add("budget")
        out.paths.update(current)
        return out

    def _eval_binary(
        self,
        node: Any,
        parsed: JsParseResult,
        env: dict[str, _Binding],
        depth: int,
    ) -> _Eval:
        left = node.child_by_field_name("left")
        right = node.child_by_field_name("right")
        operator = node.child_by_field_name("operator")
        if left is None or right is None or operator is None:
            return _Eval(reasons={"unsupported"})
        op = node_text(parsed.source_bytes, operator)
        if op in {"||", "??"}:
            out = self._eval(left, parsed, env, depth + 1)
            out.merge(self._eval(right, parsed, env, depth + 1))
            return out
        if op != "+":
            return _Eval(reasons={"unsupported"})
        lres = self._eval(left, parsed, env, depth + 1)
        rres = self._eval(right, parsed, env, depth + 1)
        lchoices, lok = _string_choices(lres)
        rchoices, rok = _string_choices(rres)
        if not lok or not rok:
            out = _Eval()
            out.merge(lres)
            out.merge(rres)
            return out
        out = _Eval()
        out.reasons.update(lres.reasons - {"runtime"})
        out.reasons.update(rres.reasons - {"runtime"})
        for a in lchoices:
            for b in rchoices:
                out.paths.add(a + b)
        if len(out.paths) > _MAX_ALTERNATIVES:
            out.paths = set(sorted(out.paths)[:_MAX_ALTERNATIVES])
            out.reasons.add("budget")
        return out

    def _eval_member(
        self,
        node: Any,
        parsed: JsParseResult,
        env: dict[str, _Binding],
        depth: int,
    ) -> _Eval:
        base = node.child_by_field_name("object")
        if base is None:
            return _Eval(reasons={"unsupported"})
        objects = self._object_nodes(base, parsed, env, depth + 1)
        out = _Eval()
        if objects.reasons:
            out.reasons.update(objects.reasons)

        if node.type == "member_expression":
            prop = node.child_by_field_name("property")
            if prop is None:
                return _Eval(reasons={"unsupported"})
            raw_key = string_literal_value(parsed.source_bytes, prop)
            key_choices: set[str] | None = (
                {raw_key} if raw_key is not None else {node_text(parsed.source_bytes, prop)}
            )
            unknown_key = False
        else:
            index = node.child_by_field_name("index")
            if index is None:
                return _Eval(reasons={"unsupported"})
            keyres = self._eval(index, parsed, env, depth + 1)
            if keyres.reasons - {"runtime"}:
                out.reasons.update(keyres.reasons - {"runtime"})
                return out
            if keyres.paths:
                key_choices = set(keyres.paths)
                unknown_key = "runtime" in keyres.reasons
            else:
                key_choices = None
                unknown_key = True

        for obj in objects.bindings:
            node_obj = _unwrap(obj.node)
            if node_obj is None:
                out.reasons.add("unsupported")
                continue
            if node_obj.type == "array":
                props = self._array_nodes(node_obj, obj.parsed, obj.env)
            elif node_obj.type == "object":
                props = self._object_properties(node_obj, obj.parsed, obj.env)
            else:
                out.reasons.add("unsupported")
                continue
            if props is None:
                out.reasons.add("unsupported")
                continue
            if unknown_key:
                for value in props.values():
                    out.merge(self._eval_binding(value, depth + 1))
            else:
                for key in sorted(key_choices or ()):
                    value = props.get(key)
                    if value is not None:
                        out.merge(self._eval_binding(value, depth + 1))
                    else:
                        out.reasons.add("runtime")
        if not objects.bindings and not out.reasons:
            out.reasons.add("runtime")
        return out

    def _object_nodes(
        self,
        expr: Any,
        parsed: JsParseResult,
        env: dict[str, _Binding],
        depth: int,
    ) -> _ObjectNodes:
        node = _unwrap(expr)
        if node is None:
            return _ObjectNodes(reasons={"unsupported"})
        if node.type in {"object", "array"}:
            return _ObjectNodes(bindings=[_Binding(node, parsed, env)])
        if node.type == "identifier":
            binding = self._lookup(node_text(parsed.source_bytes, node), parsed, env, depth + 1)
            if binding is None:
                return _ObjectNodes(reasons={"runtime"})
            inner = _unwrap(binding.node)
            if inner is not None and inner.type in {"object", "array"}:
                return _ObjectNodes(
                    bindings=[_Binding(inner, binding.parsed, binding.env)]
                )
            return _ObjectNodes(reasons={"unsupported"})
        if node.type == "call_expression":
            return _ObjectNodes(reasons={"unsupported"})
        return _ObjectNodes(reasons={"unsupported"})

    def _object_properties(
        self, node: Any, parsed: JsParseResult, env: dict[str, _Binding]
    ) -> dict[str, _Binding] | None:
        props: dict[str, _Binding] = {}
        for child in node.children:
            if child.type == "comment":
                continue
            if child.type in {"{", "}", ","}:
                continue
            if child.type in {
                "shorthand_property_identifier",
                "shorthand_property_identifier_pattern",
            }:
                key = node_text(parsed.source_bytes, child)
                props[key] = _Binding(child, parsed, env)
                continue
            if child.type != "pair":
                return None
            key_node = child.child_by_field_name("key")
            value_node = child.child_by_field_name("value")
            if key_node is None or value_node is None:
                return None
            if key_node.type in {"property_identifier", "number"}:
                key = node_text(parsed.source_bytes, key_node)
            elif key_node.type == "string":
                key = string_literal_value(parsed.source_bytes, key_node)
            else:
                return None
            if key is None:
                return None
            props[key] = _Binding(value_node, parsed, env)
        return props

    def _array_nodes(
        self, node: Any, parsed: JsParseResult, env: dict[str, _Binding]
    ) -> dict[str, _Binding] | None:
        props: dict[str, _Binding] = {}
        index = 0
        for child in node.children:
            if child.type in {"[", "]", ","} or child.type == "comment":
                continue
            props[str(index)] = _Binding(child, parsed, env)
            index += 1
        return props

    def _eval_call(
        self,
        call: Any,
        parsed: JsParseResult,
        env: dict[str, _Binding],
        depth: int,
    ) -> _Eval:
        callee = call.child_by_field_name("function")
        if callee is None or callee.type != "identifier":
            return _Eval(reasons={"unsupported"})
        name = node_text(parsed.source_bytes, callee)
        binding = self._lookup(name, parsed, env, depth + 1)
        if binding is None:
            return _Eval(reasons={"runtime"})
        fn = _unwrap(binding.node)
        if fn is None or fn.type not in _FUNCTION_NODES:
            return _Eval(reasons={"unsupported"})
        key = (str(binding.parsed.path), fn.start_byte)
        if key in self._active:
            return _Eval(reasons={"budget"})
        self._active.add(key)
        try:
            params = _function_params(fn, binding.parsed)
            if params is None:
                return _Eval(reasons={"unsupported"})
            args = _call_arguments(call)
            if any(arg.type == "spread_element" for arg in args):
                return _Eval(reasons={"unsupported"})
            call_env = dict(binding.env)
            for index, (param, default) in enumerate(params):
                if index < len(args):
                    call_env[param] = _Binding(args[index], parsed, env)
                elif default is not None:
                    call_env[param] = _Binding(default, binding.parsed, call_env)
                else:
                    return _Eval(reasons={"runtime"})
            body = fn.child_by_field_name("body")
            if body is None:
                return _Eval(reasons={"unsupported"})
            if fn.type == "arrow_function" and body.type != "statement_block":
                return self._eval(body, binding.parsed, call_env, depth + 1)
            self._collect_local_consts(body, binding.parsed, call_env)
            returns = _collect_returns(body, binding.parsed)
            if not returns:
                return _Eval(reasons={"runtime"})
            out = _Eval()
            for ret in returns:
                inner = next(iter(ret.named_children), None)
                if inner is None:
                    out.reasons.add("runtime")
                else:
                    out.merge(self._eval(inner, binding.parsed, call_env, depth + 1))
            return out
        finally:
            self._active.discard(key)

    # -- symbol lookup -----------------------------------------------------

    def _lookup(
        self,
        name: str,
        parsed: JsParseResult,
        env: dict[str, _Binding],
        depth: int,
    ) -> _Binding | None:
        if depth > _MAX_DEPTH:
            return None
        if name in env:
            return env[name]
        local = _find_module_declaration(parsed, name)
        if local is not None:
            return _Binding(local, parsed, {})
        imports = extract_import_bindings(parsed)
        imported = imports.get(name)
        if imported is None or imported.kind not in {"named", "default"}:
            return None
        try:
            rel = parsed.path.resolve().relative_to(self.project_dir).as_posix()
        except (OSError, ValueError):
            return None
        target = resolve_module_specifier(self.project_dir, Path(rel), imported.module)
        if target is None:
            return None
        return self._resolve_export(
            self._parse(self.project_dir / target),
            name if imported.kind == "default" else imported.imported,
            imported.kind == "default",
            0,
        )

    def _resolve_export(
        self,
        parsed: JsParseResult,
        name: str,
        is_default: bool,
        hops: int,
    ) -> _Binding | None:
        if not parsed.ok or parsed.root is None or parsed.root.has_error or hops > 2:
            return None
        node = find_exported_initializer(parsed, None, default=True) if is_default else None
        if node is None and not is_default:
            node = find_exported_declaration(parsed, name)
        if node is None:
            spec = find_export_specifier_source(parsed, name)
            if spec is None:
                return None
            try:
                rel = parsed.path.resolve().relative_to(self.project_dir).as_posix()
            except (OSError, ValueError):
                return None
            target = resolve_module_specifier(self.project_dir, Path(rel), spec.module)
            if target is None:
                return None
            next_name = name if spec.imported == "*" else spec.imported
            return self._resolve_export(
                self._parse(self.project_dir / target), next_name, False, hops + 1
            )
        return _Binding(node, parsed, {})

    def _parse(self, path: Path) -> JsParseResult:
        key = path.resolve()
        cached = self._parsed.get(key)
        if cached is None:
            cached = parse_js_ts(key)
            self._parsed[key] = cached
        return cached

    def _collect_local_consts(
        self,
        body: Any,
        parsed: JsParseResult,
        env: dict[str, _Binding],
    ) -> None:
        def walk(node: Any) -> None:
            if node is not body and node.type in _FUNCTION_NODES:
                return
            if node.type == "variable_declarator":
                name_node = node.child_by_field_name("name")
                value = node.child_by_field_name("value")
                if (
                    name_node is not None
                    and name_node.type == "identifier"
                    and value is not None
                ):
                    name = node_text(parsed.source_bytes, name_node)
                    env.setdefault(name, _Binding(value, parsed, env))
            for child in node.children:
                walk(child)

        walk(body)


@dataclass
class _ObjectNodes:
    bindings: list[_Binding] = field(default_factory=list)
    reasons: set[str] = field(default_factory=set)


def _unwrap(node: Any) -> Any | None:
    while node is not None and node.type in _WRAPPERS:
        inner = next(iter(node.named_children), None)
        if inner is None:
            return None
        node = inner
    return node


def _string_choices(result: _Eval) -> tuple[list[str], bool]:
    if result.reasons - {"runtime"}:
        return [], False
    choices = sorted(result.paths)
    if result.reasons == {"runtime"} or (result.paths and "runtime" in result.reasons):
        choices.append(_HOLE)
    return choices, bool(choices)


def _object_property_node(node: Any, parsed: JsParseResult, prop: str) -> Any | None:
    for child in node.children:
        if child.type in {
            "shorthand_property_identifier",
            "shorthand_property_identifier_pattern",
        }:
            if node_text(parsed.source_bytes, child) == prop:
                return child
            continue
        if child.type != "pair":
            continue
        key = child.child_by_field_name("key")
        value = child.child_by_field_name("value")
        if key is None or value is None:
            continue
        if key.type == "property_identifier" and node_text(parsed.source_bytes, key) == prop:
            return value
        if key.type == "string" and string_literal_value(parsed.source_bytes, key) == prop:
            return value
    return None


def _find_module_declaration(parsed: JsParseResult, name: str) -> Any | None:
    if not parsed.ok or parsed.root is None:
        return None
    found: Any | None = None

    def walk(node: Any) -> None:
        nonlocal found
        if found is not None:
            return
        if node.type == "variable_declarator":
            name_node = node.child_by_field_name("name")
            value = node.child_by_field_name("value")
            if (
                name_node is not None
                and name_node.type == "identifier"
                and node_text(parsed.source_bytes, name_node) == name
                and value is not None
            ):
                found = value
                return
        if node.type == "function_declaration":
            name_node = node.child_by_field_name("name")
            if name_node is not None and node_text(parsed.source_bytes, name_node) == name:
                found = node
            return
        if node.type in {"function_expression", "arrow_function", "class_declaration"}:
            return
        for child in node.children:
            walk(child)

    walk(parsed.root)
    return found


def _function_params(fn: Any, parsed: JsParseResult) -> list[tuple[str, Any | None]] | None:
    params_node = fn.child_by_field_name("parameters")
    if params_node is None:
        if fn.type == "arrow_function":
            single = fn.child_by_field_name("parameter")
            if single is not None and single.type == "identifier":
                return [(node_text(parsed.source_bytes, single), None)]
        return []
    params: list[tuple[str, Any | None]] = []
    for child in params_node.named_children:
        if child.type == "identifier":
            params.append((node_text(parsed.source_bytes, child), None))
            continue
        if child.type not in {"required_parameter", "optional_parameter"}:
            return None
        name_node = None
        default_node = None
        for part in child.named_children:
            if part.type == "identifier" and name_node is None:
                name_node = part
            elif part.type == "type_annotation":
                continue
            elif part.type not in {"identifier"}:
                default_node = part
        if name_node is None:
            return None
        params.append((node_text(parsed.source_bytes, name_node), default_node))
    return params


def _call_arguments(call: Any) -> list[Any]:
    args = call.child_by_field_name("arguments")
    if args is None:
        return []
    return [child for child in args.named_children]


def _collect_returns(body: Any, parsed: JsParseResult) -> list[Any]:
    returns: list[Any] = []

    def walk(node: Any) -> None:
        if node is not body and node.type in _FUNCTION_NODES:
            return
        if node.type == "return_statement":
            returns.append(node)
        for child in node.children:
            walk(child)

    walk(body)
    return returns
