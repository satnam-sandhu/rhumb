"""The single Python parsing entry for backend extraction.

Python route declarations are decorators, calls and module-level assignments, so
the standard library ``ast`` plus a tiny symbol table is enough. Nothing here
imports or executes user code. Every failure is returned as a parse result with
``ok=False`` so the caller can record a gap instead of crashing the scan.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, Sequence

PYTHON_EXTENSIONS: tuple[str, ...] = (".py",)


@dataclass(frozen=True)
class PyParseResult:
    path: Path
    ok: bool
    detail: str = ""
    source: str = ""
    tree: ast.Module | None = None


def parse_python(path: str | Path, source: str | None = None) -> PyParseResult:
    """Parse one ``.py`` file; never raises for bad or undecodable source."""
    path = Path(path)
    try:
        text = source if source is not None else path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        return PyParseResult(path, False, f"decode failed: {exc}")
    except OSError as exc:
        return PyParseResult(path, False, str(exc))
    try:
        tree = ast.parse(text, filename=str(path))
    except SyntaxError as exc:
        where = f"line {exc.lineno}" if exc.lineno else "unknown line"
        return PyParseResult(path, False, f"syntax error: {exc.msg} ({where})", text)
    return PyParseResult(path, True, "", text, tree)


def string_literal(node: ast.AST | None) -> str | None:
    """Return the value of a plain string constant, or ``None``."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def dotted_name(node: ast.AST | None) -> str | None:
    """Render a Name/Attribute chain (``users.router``), else ``None``."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = dotted_name(node.value)
        if base is None:
            return None
        return f"{base}.{node.attr}"
    return None


def _call_head(node: ast.AST) -> str | None:
    """The last identifier in a call target: ``fa.FastAPI`` → ``FastAPI``."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def keyword_call(node: ast.Call, *names: str) -> ast.AST | None:
    """The value of the first matching keyword argument."""
    wanted = set(names)
    for keyword in node.keywords:
        if keyword.arg in wanted:
            return keyword.value
    return None


def string_keyword(node: ast.Call, *names: str) -> str | None:
    return string_literal(keyword_call(node, *names))


def module_body(tree: ast.Module) -> Iterator[ast.stmt]:
    """Module statements, descending through ``if``/``try`` but not functions.

    ``app = FastAPI()`` under ``if __name__ == "__main__":`` is a real app; a
    fixture that builds one inside a test function is not part of the service.
    """
    stack: list[ast.stmt] = list(reversed(tree.body))
    while stack:
        node = stack.pop()
        yield node
        if isinstance(node, ast.If):
            stack.extend(reversed(node.body))
            stack.extend(reversed(node.orelse))
        elif isinstance(node, ast.Try):
            stack.extend(reversed(node.body))
            for handler in node.handlers:
                stack.extend(reversed(handler.body))
            stack.extend(reversed(node.orelse))
            stack.extend(reversed(node.finalbody))
        elif isinstance(node, ast.With):
            stack.extend(reversed(node.body))


@dataclass(frozen=True)
class Binding:
    """One bound name from an import statement."""

    local: str
    module: str | None
    #: ``None`` means the binding is the module object itself.
    name: str | None


@dataclass(frozen=True)
class ModuleIndex:
    """Module ↔ file lookup for one backend project root."""

    root: Path
    module_by_path: dict[Path, str]
    path_by_module: dict[str, Path]
    package_by_path: dict[Path, bool]

    def module_for(self, path: Path) -> str:
        return self.module_by_path.get(path.resolve(), "")

    def is_package(self, path: Path) -> bool:
        return self.package_by_path.get(path.resolve(), False)


def build_module_index(root: Path, files: Sequence[Path]) -> ModuleIndex:
    """Map every ``.py`` file under ``root`` to its dotted module name."""
    root = root.resolve()
    module_by_path: dict[Path, str] = {}
    path_by_module: dict[str, Path] = {}
    package_by_path: dict[Path, bool] = {}
    for path in sorted(files):
        resolved = path.resolve()
        try:
            relative = resolved.relative_to(root)
        except ValueError:
            continue
        parts = list(relative.with_suffix("").parts)
        is_package = bool(parts) and parts[-1] == "__init__"
        if is_package:
            parts = parts[:-1]
        module = ".".join(parts)
        module_by_path[resolved] = module
        path_by_module.setdefault(module, resolved)
        package_by_path[resolved] = is_package
    return ModuleIndex(
        root=root,
        module_by_path=module_by_path,
        path_by_module=path_by_module,
        package_by_path=package_by_path,
    )


def resolve_from_module(index: ModuleIndex, path: Path, node: ast.ImportFrom) -> str | None:
    """Absolute module named by an ``ImportFrom`` relative to its file."""
    module = index.module_for(path)
    base = module.split(".") if module else []
    if not index.is_package(path):
        base = base[:-1]
    if node.level:
        drop = node.level - 1
        if drop:
            base = base[: len(base) - drop] if drop <= len(base) else []
        if node.module:
            base = base + node.module.split(".")
    else:
        base = node.module.split(".") if node.module else []
    return ".".join(base) or None


def import_bindings(index: ModuleIndex, path: Path, tree: ast.Module) -> dict[str, Binding]:
    """Bound names → what they refer to (module, imported object, or submodule)."""
    bindings: dict[str, Binding] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    bindings[alias.asname] = Binding(alias.asname, alias.name, None)
                else:
                    head = alias.name.split(".")[0]
                    bindings[head] = Binding(head, head, None)
        elif isinstance(node, ast.ImportFrom):
            base = resolve_from_module(index, path, node)
            for alias in node.names:
                if alias.name == "*":
                    continue
                local = alias.asname or alias.name
                # ``from app import users`` can bind a submodule; prefer that
                # over treating ``users.router`` as an attribute of an object.
                if base:
                    child = f"{base}.{alias.name}"
                    if child in index.path_by_module:
                        bindings[local] = Binding(local, child, None)
                        continue
                bindings[local] = Binding(local, base, alias.name)
    return bindings


@dataclass(frozen=True)
class ObjectRef:
    """A module-level object identity: ``module.var``."""

    module: str | None
    name: str


def resolve_object(
    expr: ast.AST | None,
    *,
    module: str,
    bindings: dict[str, Binding],
    index: ModuleIndex,
) -> ObjectRef | None:
    """Resolve an expression to a module-level object, without guessing.

    Handles ``router``, ``users.router`` (after ``import app.users`` /
    ``from . import users``) and imported locals. Anything else returns
    ``None`` so the caller can emit a gap.
    """
    if isinstance(expr, ast.Name):
        binding = bindings.get(expr.id)
        if binding is None:
            return ObjectRef(module, expr.id)
        if binding.name is None:
            return None
        return ObjectRef(binding.module, binding.name)

    if isinstance(expr, ast.Attribute):
        dotted = dotted_name(expr)
        if dotted is None:
            return None
        parts = dotted.split(".")
        head = bindings.get(parts[0])
        if head is None or head.name is not None or head.module is None:
            return None
        # ``from .routes import users`` binds the module itself; ``users.router``
        # is (module, "router"). ``import app.users`` binds the top package, so
        # walk the attribute chain until the module prefix exists on disk.
        for split in range(1, len(parts)):
            candidate = ".".join([head.module, *parts[1:split]])
            if len(parts) - split != 1:
                continue
            if candidate in index.path_by_module:
                return ObjectRef(candidate, parts[split])
        return None
    return None


def constructor_name(expr: ast.AST, bindings: dict[str, Binding]) -> str | None:
    """Resolve what a call target constructs, honouring ``import ... as ...``."""
    head = _call_head(expr)
    if head is None:
        return None
    if isinstance(expr, ast.Name):
        binding = bindings.get(expr.id)
        if binding is not None and binding.name:
            return binding.name
    return head
