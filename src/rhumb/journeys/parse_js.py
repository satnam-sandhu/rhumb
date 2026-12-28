"""Shared JS/TS parsing shell (hybrid A+B).

Framework plugins for react-router, angular, vue-router (TS config), and
navigation extraction should call into this module instead of owning parsers.

v1: tree-sitter TS/TSX/JS/JSX (option A).
v1.1: TypeScript binder miss-path (option B) — same interface, optional backend.

Vue SFC / Svelte parsers are NOT here — those live in framework plugins
(``vue_router``, ``sveltekit``) and may call this only for ``.ts``/``.js`` slices.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

#: Resolution order for a relative module specifier with no suffix.
SOURCE_EXTENSIONS: tuple[str, ...] = (".tsx", ".ts", ".jsx", ".js", ".mjs", ".cjs")


@dataclass
class JsParseResult:
    """Syntax tree from the hybrid engine (tree-sitter today)."""

    path: Path
    backend: str  # tree_sitter | typescript | regex
    ok: bool
    detail: str = ""
    source: str = ""
    source_bytes: bytes = b""
    _tree: Any = field(default=None, repr=False, compare=False)

    @property
    def root(self) -> Any | None:
        if self._tree is None:
            return None
        return self._tree.root_node


def parse_js_ts(path: Path, source: str | None = None) -> JsParseResult:
    """Parse a .ts/.tsx/.js/.jsx file via the hybrid engine.

    Layer A (tree-sitter) is the default. Layer B (TypeScript binder) plugs in
    later behind this same entry for unresolved symbols only.
    """
    path = Path(path)
    try:
        text = source if source is not None else path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        # A vendored latin-1 file must not abort a whole scan. Non-UTF-8 source
        # is a coverage fact, not a crash.
        return JsParseResult(
            path=path,
            backend="tree_sitter",
            ok=False,
            detail=f"decode failed: {exc}",
        )
    except OSError as exc:
        return JsParseResult(
            path=path,
            backend="tree_sitter",
            ok=False,
            detail=f"read failed: {exc}",
        )

    source_bytes = text.encode("utf-8")

    try:
        from tree_sitter import Language, Parser
        import tree_sitter_javascript as ts_js
        import tree_sitter_typescript as ts_ts
    except ImportError as exc:
        return JsParseResult(
            path=path,
            backend="tree_sitter",
            ok=False,
            detail=f"tree-sitter not available: {exc}",
            source=text,
            source_bytes=source_bytes,
        )

    suffix = path.suffix.lower()
    if suffix == ".tsx":
        language = Language(ts_ts.language_tsx())
    elif suffix == ".ts":
        language = Language(ts_ts.language_typescript())
    elif suffix in {".jsx", ".js", ".mjs", ".cjs"}:
        language = Language(ts_js.language())
    else:
        return JsParseResult(
            path=path,
            backend="tree_sitter",
            ok=False,
            detail=f"unsupported suffix: {suffix}",
            source=text,
            source_bytes=source_bytes,
        )

    parser = Parser(language)
    tree = parser.parse(source_bytes)
    return JsParseResult(
        path=path,
        backend="tree_sitter",
        ok=True,
        detail="",
        source=text,
        source_bytes=source_bytes,
        _tree=tree,
    )


def node_text(source_bytes: bytes, node: Any) -> str:
    """Decode node span using tree-sitter byte offsets (UTF-8 safe)."""
    return source_bytes[node.start_byte : node.end_byte].decode("utf-8")


def string_literal_value(source_bytes: bytes, node: Any) -> str | None:
    """Unwrap a tree-sitter string / template_string node to its content."""
    if node is None:
        return None
    if node.type == "string":
        raw = node_text(source_bytes, node)
        if len(raw) >= 2 and raw[0] in {"'", '"'} and raw[-1] == raw[0]:
            return raw[1:-1]
        return raw
    if node.type == "template_string":
        raw = node_text(source_bytes, node)
        if "${" in raw:
            return None
        if len(raw) >= 2 and raw[0] == "`" and raw[-1] == "`":
            return raw[1:-1]
        return raw
    return None


def extract_imports(result: JsParseResult) -> dict[str, str]:
    """Map local binding name → module specifier (e.g. Home → ./pages/Home)."""
    if not result.ok or result.root is None:
        return {}

    source_bytes = result.source_bytes
    imports: dict[str, str] = {}

    def walk(node: Any) -> None:
        if node.type == "import_statement":
            module = None
            for child in node.children:
                if child.type == "string":
                    module = string_literal_value(source_bytes, child)
            if not module:
                return
            for child in node.children:
                if child.type != "import_clause":
                    continue
                _collect_import_clause(source_bytes, child, module, imports)
            return
        for child in node.children:
            walk(child)

    walk(result.root)
    return imports


@dataclass(frozen=True)
class ImportBinding:
    """One local name imported from a module.

    ``extract_imports()`` collapses ``import { capture as phCapture }`` to
    ``{"phCapture": "posthog-js"}``, which loses the exported name a cross-file
    lookup needs. This keeps it.
    """

    module: str
    imported: str  # "default" | "*" | the exported name
    kind: str  # "default" | "named" | "namespace"


def extract_import_bindings(result: JsParseResult) -> dict[str, ImportBinding]:
    """Map local binding name → ``ImportBinding`` (module, imported, kind)."""
    if not result.ok or result.root is None:
        return {}

    source_bytes = result.source_bytes
    bindings: dict[str, ImportBinding] = {}

    def walk(node: Any) -> None:
        if node.type == "import_statement":
            module = None
            for child in node.children:
                if child.type == "string":
                    module = string_literal_value(source_bytes, child)
            if not module:
                return
            for child in node.children:
                if child.type != "import_clause":
                    continue
                _collect_bindings(source_bytes, child, module, bindings)
            return
        for child in node.children:
            walk(child)

    walk(result.root)
    return bindings


def _collect_bindings(
    source_bytes: bytes,
    clause: Any,
    module: str,
    bindings: dict[str, ImportBinding],
) -> None:
    for child in clause.children:
        if child.type == "identifier":
            bindings[node_text(source_bytes, child)] = ImportBinding(
                module=module, imported="default", kind="default"
            )
        elif child.type == "named_imports":
            for spec in child.children:
                if spec.type != "import_specifier":
                    continue
                names = [c for c in spec.children if c.type == "identifier"]
                if not names:
                    continue
                imported = node_text(source_bytes, names[0])
                local = node_text(source_bytes, names[-1])
                bindings[local] = ImportBinding(
                    module=module, imported=imported, kind="named"
                )
        elif child.type == "namespace_import":
            for ident in child.children:
                if ident.type == "identifier":
                    bindings[node_text(source_bytes, ident)] = ImportBinding(
                        module=module, imported="*", kind="namespace"
                    )


def resolve_relative_module(
    project_dir: Path, importer_file: Path, module: str
) -> str | None:
    """Resolve ``./x`` → project-relative POSIX path, or ``None``.

    Deliberately never guesses a path for a file that does not exist: a guessed
    page file would let a caller claim ``high`` confidence for a link that points
    at nothing. (``react_router`` keeps its own guess fallback for component
    display; that behaviour is frozen by the ``--journey`` goldens.)
    """
    if not module.startswith("."):
        return None
    project_dir = Path(project_dir).resolve()
    base = (project_dir / importer_file.parent / module).resolve()
    candidates = [base] if base.suffix else [base.with_suffix(ext) for ext in SOURCE_EXTENSIONS]
    if not base.suffix:
        candidates.extend(base / f"index{ext}" for ext in SOURCE_EXTENSIONS)
    for candidate in candidates:
        if candidate.is_file():
            try:
                return candidate.relative_to(project_dir).as_posix()
            except ValueError:
                return None
    return None


def _strip_jsonc(text: str) -> str:
    out: list[str] = []
    i = 0
    in_string = False
    escape = False
    while i < len(text):
        ch = text[i]
        if in_string:
            out.append(ch)
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
            i += 1
            continue
        if ch == '"':
            in_string = True
            out.append(ch)
            i += 1
            continue
        if ch == "/" and i + 1 < len(text) and text[i + 1] == "/":
            while i < len(text) and text[i] not in "\r\n":
                i += 1
            continue
        if ch == "/" and i + 1 < len(text) and text[i + 1] == "*":
            i += 2
            while i + 1 < len(text) and not (text[i] == "*" and text[i + 1] == "/"):
                i += 1
            i += 2
            continue
        out.append(ch)
        i += 1
    return re.sub(r",\s*([}\]])", r"\1", "".join(out))


def load_path_aliases(project_dir: Path) -> tuple[Path, list[tuple[str, list[str]]]]:
    """Load tsconfig/jsconfig ``compilerOptions.paths`` aliases."""
    project_dir = Path(project_dir).resolve()
    for name in ("tsconfig.json", "jsconfig.json"):
        candidate = project_dir / name
        if not candidate.is_file():
            continue
        try:
            data = json.loads(_strip_jsonc(candidate.read_text(encoding="utf-8")))
        except (OSError, json.JSONDecodeError):
            continue
        options = data.get("compilerOptions") if isinstance(data, dict) else None
        if not isinstance(options, dict):
            return project_dir, []
        base_url = options.get("baseUrl")
        base = (project_dir / base_url).resolve() if isinstance(base_url, str) else project_dir
        aliases: list[tuple[str, list[str]]] = []
        raw_paths = options.get("paths")
        if isinstance(raw_paths, dict):
            for pattern, targets in raw_paths.items():
                if not isinstance(pattern, str) or not isinstance(targets, list):
                    continue
                cleaned = [target for target in targets if isinstance(target, str)]
                if cleaned:
                    aliases.append((pattern, cleaned))
        return base, aliases
    return project_dir, []


def _module_candidates(base: Path) -> list[Path]:
    if base.suffix:
        return [base] if base.is_file() else []
    candidates = [base.with_suffix(ext) for ext in SOURCE_EXTENSIONS]
    candidates.extend(base / f"index{ext}" for ext in SOURCE_EXTENSIONS)
    return [candidate for candidate in candidates if candidate.is_file()]


def resolve_module_specifier(
    project_dir: Path, importer_file: Path, module: str
) -> str | None:
    """Resolve a relative or tsconfig/jsconfig-aliased module to a real file.

    Returns a project-relative POSIX path, or ``None`` when no existing file
    matches. Never guesses a file that is not on disk.
    """
    project_dir = Path(project_dir).resolve()
    if module.startswith("."):
        return resolve_relative_module(project_dir, importer_file, module)

    base, aliases = load_path_aliases(project_dir)
    for pattern, targets in aliases:
        star = pattern.find("*")
        if star < 0:
            if module != pattern:
                continue
            matched = ""
        else:
            prefix, suffix = pattern[:star], pattern[star + 1 :]
            if not module.startswith(prefix) or not module.endswith(suffix):
                continue
            matched = module[len(prefix) : len(module) - len(suffix) if suffix else None]
        for target in targets:
            target_path = target.replace("*", matched) if "*" in target else target
            for candidate in _module_candidates((base / target_path).resolve()):
                try:
                    return candidate.resolve().relative_to(project_dir).as_posix()
                except ValueError:
                    return candidate.as_posix()
    return None


@dataclass(frozen=True)
class ExportSpecifier:
    """``export { X as Y } from "./mod"`` / ``export * from "./mod"``."""

    module: str
    imported: str  # exported name in ``module``; "*" for a star re-export


def find_export_specifier_source(parsed: JsParseResult, name: str) -> ExportSpecifier | None:
    """Find a barrel re-export that supplies ``name`` (one hop, no recursion)."""
    if not parsed.ok or parsed.root is None:
        return None
    source_bytes = parsed.source_bytes
    found: ExportSpecifier | None = None

    def walk(node: Any) -> None:
        nonlocal found
        if found is not None:
            return
        if node.type == "export_statement":
            module = None
            for child in node.children:
                if child.type == "string":
                    module = string_literal_value(source_bytes, child)
            if module:
                for child in node.children:
                    if child.type == "export_clause":
                        for spec in child.children:
                            if spec.type != "export_specifier":
                                continue
                            names = [c for c in spec.children if c.type == "identifier"]
                            if not names:
                                continue
                            local = node_text(source_bytes, names[0])
                            exported = node_text(source_bytes, names[-1])
                            if name in {local, exported}:
                                found = ExportSpecifier(module=module, imported=local)
                                return
                    if child.type == "*":
                        found = ExportSpecifier(module=module, imported="*")
                        return
        for child in node.children:
            walk(child)

    walk(parsed.root)
    return found


def same_file_string_constants(parsed: JsParseResult) -> dict[str, str]:
    """``const NAME = "literal"`` map for one file (first declaration wins)."""
    if not parsed.ok or parsed.root is None:
        return {}
    source_bytes = parsed.source_bytes
    constants: dict[str, str] = {}

    def walk(node: Any) -> None:
        if node.type == "variable_declarator":
            name = None
            init = None
            for child in node.children:
                if child.type == "identifier" and name is None:
                    name = node_text(source_bytes, child)
                elif child.type in {"=", "type_annotation"}:
                    continue
                elif name is not None and init is None:
                    init = child
            if name is not None and init is not None:
                literal = string_literal_value(source_bytes, init)
                if literal is not None:
                    constants.setdefault(name, literal)
            return
        for child in node.children:
            walk(child)

    walk(parsed.root)
    return constants


def object_literal_properties(parsed: JsParseResult, init: Any) -> dict[str, str]:
    """Static string properties of an object literal node (``{A: "a"}``)."""
    if init is None or init.type != "object":
        return {}
    source_bytes = parsed.source_bytes
    properties: dict[str, str] = {}
    for child in init.children:
        if child.type != "pair":
            continue
        key = None
        value_node = None
        for part in child.children:
            if part.type in {"property_identifier", "string", "identifier"} and key is None:
                key = string_literal_value(source_bytes, part) or node_text(source_bytes, part)
            elif key is not None and value_node is None and part.type not in {":"}:
                value_node = part
        if key is None or value_node is None:
            continue
        literal = string_literal_value(source_bytes, value_node)
        if literal is not None:
            properties[key] = literal
    return properties


@dataclass(frozen=True)
class MissPathResult:
    """Layer B lite — follow one import to its defining module (no full typecheck)."""

    ok: bool
    module_path: Path | None = None
    parsed: JsParseResult | None = None
    binding_node: Any | None = field(default=None, hash=False, compare=False)
    detail: str = ""


def follow_export(
    project_dir: Path,
    importer_file: Path,
    local_name: str,
    imports: dict[str, str],
    *,
    resolve_file: Any = None,
    imported_name: str | None = None,
) -> MissPathResult:
    """Resolve ``local_name`` via import map → re-parse target → find export init node.

    ``imported_name`` is the name the target module actually exports: for
    ``import { EVENTS as E }`` the local name is ``E`` but the lookup must use
    ``EVENTS``. It defaults to ``local_name`` so existing callers are unaffected.

    This is the hybrid miss-path (architecture option B) without a full ``tsc`` project
    typecheck. Callers pass ``resolve_file`` to map a module specifier to a relative path.
    """
    module = imports.get(local_name)
    if not module:
        return MissPathResult(ok=False, detail=f"no import for {local_name}")
    if resolve_file is None:
        return MissPathResult(ok=False, detail="resolve_file callback required")

    target = resolve_file(project_dir, importer_file, module)
    if target is None:
        return MissPathResult(ok=False, detail=f"cannot resolve module {module}")

    abs_target = Path(target)
    if not abs_target.is_absolute():
        abs_target = (project_dir / target).resolve()
    if not abs_target.is_file():
        return MissPathResult(ok=False, detail=f"module file missing: {target}")

    parsed = parse_js_ts(abs_target)
    if not parsed.ok or parsed.root is None:
        return MissPathResult(
            ok=False,
            module_path=abs_target,
            parsed=parsed,
            detail=parsed.detail or "parse failed",
        )

    binding = find_exported_initializer(parsed, imported_name or local_name)
    if binding is None:
        binding = find_exported_initializer(parsed, None, default=True)

    if binding is None:
        return MissPathResult(
            ok=False,
            module_path=abs_target,
            parsed=parsed,
            detail=f"export binding not found: {local_name}",
        )

    return MissPathResult(
        ok=True,
        module_path=abs_target,
        parsed=parsed,
        binding_node=binding,
        detail="",
    )


def find_exported_initializer(
    parsed: JsParseResult,
    name: str | None,
    *,
    default: bool = False,
) -> Any | None:
    """Return the RHS node of ``export const name = <node>`` or ``export default <node>``."""
    if not parsed.ok or parsed.root is None:
        return None
    source_bytes = parsed.source_bytes
    found: Any | None = None

    def walk(node: Any) -> None:
        nonlocal found
        if found is not None:
            return
        if node.type == "export_statement":
            children = list(node.children)
            raw = node_text(source_bytes, node)
            is_default_export = raw.lstrip().startswith("export default")
            if default and is_default_export:
                for child in children:
                    if child.type in {"array", "object", "call_expression"}:
                        found = child
                        return
                    if child.type == "identifier":
                        found = _find_local_initializer(parsed, node_text(source_bytes, child))
                        return
                return
            if name and not is_default_export:
                init = _declarator_init_for_name(source_bytes, node, name)
                if init is not None:
                    found = init
                    return
        for child in node.children:
            walk(child)

    if not default:
        walk(parsed.root)
        if found is None and name:
            found = _find_local_initializer(parsed, name)
    else:
        walk(parsed.root)
    return found


def find_exported_declaration(parsed: JsParseResult, name: str) -> Any | None:
    """Exported initializer or function declaration for ``name``.

    Function declarations are needed by static target resolvers (a helper may
    be written as ``export function helper() {}`` rather than a const arrow).
    """
    init = find_exported_initializer(parsed, name)
    if init is not None:
        return init
    if not parsed.ok or parsed.root is None:
        return None
    source_bytes = parsed.source_bytes
    found: Any | None = None

    def walk(node: Any, exported: bool = False) -> None:
        nonlocal found
        if found is not None:
            return
        here = exported or node.type == "export_statement"
        if node.type == "function_declaration" and here:
            name_node = node.child_by_field_name("name")
            if name_node is not None and node_text(source_bytes, name_node) == name:
                found = node
                return
        for child in node.children:
            walk(child, here if node.type == "export_statement" else exported)

    walk(parsed.root)
    return found


def find_local_initializer(parsed: JsParseResult, name: str) -> Any | None:
    """Initializer node of the first local ``const/let name = <node>`` in the file."""
    source_bytes = parsed.source_bytes
    found: Any | None = None

    def walk(node: Any) -> None:
        nonlocal found
        if found is not None:
            return
        if node.type == "variable_declarator":
            init = _declarator_init_for_name(source_bytes, node, name)
            if init is not None:
                found = init
                return
        for child in node.children:
            walk(child)

    walk(parsed.root)
    return found


#: Backwards-compatible private alias (existing internal call sites).
_find_local_initializer = find_local_initializer


def _declarator_init_for_name(source_bytes: bytes, node: Any, name: str) -> Any | None:
    """Inside variable_declarator or export subtree, find ``name = <init>``."""
    if node.type == "variable_declarator":
        ident = None
        init = None
        for child in node.children:
            if child.type == "identifier" and ident is None:
                ident = node_text(source_bytes, child)
            elif child.type == "=":
                continue
            elif child.type == "type_annotation":
                continue
            elif ident is not None and init is None and child.type not in {":"}:
                init = child
        if ident == name:
            return init
        return None

    for child in node.children:
        got = _declarator_init_for_name(source_bytes, child, name)
        if got is not None:
            return got
    return None


def _collect_import_clause(
    source_bytes: bytes,
    clause: Any,
    module: str,
    imports: dict[str, str],
) -> None:
    for child in clause.children:
        if child.type == "identifier":
            imports[node_text(source_bytes, child)] = module
        elif child.type == "named_imports":
            for spec in child.children:
                if spec.type != "import_specifier":
                    continue
                names = [c for c in spec.children if c.type == "identifier"]
                if not names:
                    continue
                # `Foo as Bar` → bind Bar; else Foo
                local = node_text(source_bytes, names[-1])
                imports[local] = module
        elif child.type == "namespace_import":
            for ident in child.children:
                if ident.type == "identifier":
                    imports[node_text(source_bytes, ident)] = module

def extract_symbols(result: JsParseResult) -> tuple[str, ...]:
    """Top-level declaration names, sorted and unique.

    Covers functions, classes, interfaces, type aliases, enums, variable
    declarators, and named export specifiers. Anonymous default expressions are
    skipped (there is no name to index). Parse failure yields ``()``.
    """
    if not result.ok or result.root is None:
        return ()
    source_bytes = result.source_bytes
    names: set[str] = set()
    declaration_types = {
        "function_declaration",
        "class_declaration",
        "interface_declaration",
        "type_alias_declaration",
        "enum_declaration",
    }

    def add_named(node: Any) -> None:
        name = node.child_by_field_name("name")
        if name is not None:
            names.add(node_text(source_bytes, name))

    def process(node: Any) -> None:
        if node.type in declaration_types:
            add_named(node)
            return
        if node.type in {"lexical_declaration", "variable_declaration"}:
            for declarator in node.children:
                if declarator.type != "variable_declarator":
                    continue
                name = declarator.child_by_field_name("name")
                if name is not None and name.type == "identifier":
                    names.add(node_text(source_bytes, name))
            return
        if node.type == "export_statement":
            declaration = node.child_by_field_name("declaration")
            if declaration is not None:
                process(declaration)
                return
            for clause in node.children:
                if clause.type != "export_clause":
                    continue
                for specifier in clause.children:
                    if specifier.type != "export_specifier":
                        continue
                    identifiers = [
                        item for item in specifier.children if item.type == "identifier"
                    ]
                    if identifiers:
                        # `export { other as renamed }` exports `renamed`.
                        names.add(node_text(source_bytes, identifiers[-1]))

    # Top level only: a local variable inside a component is not a symbol.
    for child in result.root.children:
        process(child)
    return tuple(sorted(names))
