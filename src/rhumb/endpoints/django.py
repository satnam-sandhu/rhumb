"""Django URLconf extraction.

Django routes are a list of ``path``/``re_path``/``include`` entries, so the
graph is a URLconf tree rather than an include-call graph. ``ROOT_URLCONF`` is
the entry point when the project declares one; otherwise every urlconf that no
other urlconf includes is treated as a root. Unreachable urlconfs are reported,
never silently mounted at ``/``.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass, field
from pathlib import Path
from typing import Sequence

from rhumb.endpoints.paths import canonical_path, join_paths
from rhumb.endpoints.python_source import (
    ModuleIndex,
    build_module_index,
    module_body,
    parse_python,
    string_literal,
)
from rhumb.endpoints.types import EndpointGap, EndpointGraph, EndpointNode
from rhumb.journeys.types import Confidence

_URLPATTERN_CALLS = frozenset({"path", "re_path", "url"})
_INCLUDE_CALLS = frozenset({"include"})


@dataclass(frozen=True)
class _UrlEntry:
    pattern: str
    line: int
    view: str | None = None
    include_module: str | None = None
    inline: tuple["_UrlEntry", ...] | None = None
    regex: bool = False


@dataclass
class _UrlConf:
    module: str
    path: Path
    entries: list[_UrlEntry] = field(default_factory=list)
    gaps: list[tuple[str, int]] = field(default_factory=list)


@dataclass(frozen=True)
class _Root:
    module: str


class DjangoEndpoints:
    framework = "django"

    def extract(self, project_dir: Path, files: Sequence[Path]) -> EndpointGraph:
        project_dir = project_dir.resolve()
        index = build_module_index(project_dir, files)
        urlconfs: dict[str, _UrlConf] = {}
        root_urlconf: str | None = None

        for path in sorted(files):
            resolved = path.resolve()
            module = index.module_for(resolved)
            result = parse_python(resolved)
            if not result.ok or result.tree is None:
                urlconfs.setdefault(module, _UrlConf(module=module, path=resolved))
                urlconfs[module].gaps.append((f"python parse failed: {result.detail}", 0))
                continue
            settings_root = _root_urlconf(result.tree)
            if settings_root and root_urlconf is None:
                root_urlconf = settings_root
            conf = _analyze_urlconf(module, resolved, result.tree)
            if conf is not None:
                urlconfs[module] = conf

        gaps: list[EndpointGap] = []
        for conf in urlconfs.values():
            for message, line in conf.gaps:
                gaps.append(
                    EndpointGap(
                        message=message,
                        source_file=_relative(conf.path, project_dir),
                        source_line=line or None,
                    )
                )

        if not urlconfs:
            return EndpointGraph(
                framework=self.framework,
                project_root=project_dir,
                gaps=(
                    EndpointGap(
                        message="no Django urlpatterns found in this project",
                    ),
                ),
                meta={"files_scanned": len(files), "urlconfs": 0},
            )

        included: set[str] = {
            entry.include_module
            for conf in urlconfs.values()
            for entry in conf.entries
            if entry.include_module
        }

        roots: list[_Root] = []
        if root_urlconf and root_urlconf in urlconfs:
            roots.append(_Root(root_urlconf))
        elif root_urlconf:
            gaps.append(
                EndpointGap(
                    message=(
                        f"ROOT_URLCONF '{root_urlconf}' did not resolve to a module "
                        "with urlpatterns; every urlconf was walked as a root"
                    )
                )
            )
        if not roots:
            roots = [
                _Root(module)
                for module in sorted(urlconfs)
                if module not in included
            ]
        if not roots:
            roots = [_Root(module) for module in sorted(urlconfs)]
            gaps.append(
                EndpointGap(
                    message=(
                        "every urlconf is included by another one (cycle); "
                        "each was walked as a root"
                    )
                )
            )

        endpoints: dict[tuple, EndpointNode] = {}
        reached: set[str] = set()
        for root in roots:
            self._walk(
                urlconfs,
                root.module,
                "",
                endpoints,
                gaps,
                reached,
                project_dir,
                stack=(),
            )

        if root_urlconf:
            for module in sorted(urlconfs):
                if module in reached or module == root_urlconf:
                    continue
                if module in included:
                    continue
                conf = urlconfs[module]
                gaps.append(
                    EndpointGap(
                        message=(
                            f"urlconf '{module}' is not reachable from "
                            f"ROOT_URLCONF '{root_urlconf}'"
                        ),
                        source_file=_relative(conf.path, project_dir),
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
                "files_scanned": len(files),
                "urlconfs": len(urlconfs),
                "root_urlconf": root_urlconf,
            },
        )

    def _walk(
        self,
        urlconfs: dict[str, _UrlConf],
        module: str,
        prefix: str,
        endpoints: dict[tuple, EndpointNode],
        gaps: list[EndpointGap],
        reached: set[str],
        project_dir: Path,
        *,
        stack: tuple[str, ...],
    ) -> None:
        if module in stack:
            conf = urlconfs.get(module)
            gaps.append(
                EndpointGap(
                    message=f"include cycle through urlconf '{module}'",
                    source_file=_relative(conf.path, project_dir) if conf else None,
                )
            )
            return
        conf = urlconfs.get(module)
        if conf is None:
            return
        reached.add(module)
        self._walk_entries(
            conf.entries,
            urlconfs,
            module,
            prefix,
            endpoints,
            gaps,
            reached,
            project_dir,
            stack=stack + (module,),
            source_path=conf.path,
        )

    def _walk_entries(
        self,
        entries: Sequence[_UrlEntry],
        urlconfs: dict[str, _UrlConf],
        module: str,
        prefix: str,
        endpoints: dict[tuple, EndpointNode],
        gaps: list[EndpointGap],
        reached: set[str],
        project_dir: Path,
        *,
        stack: tuple[str, ...],
        source_path: Path,
    ) -> None:
        for entry in entries:
            if entry.inline is not None:
                self._walk_entries(
                    entry.inline,
                    urlconfs,
                    module,
                    join_paths(prefix, entry.pattern),
                    endpoints,
                    gaps,
                    reached,
                    project_dir,
                    stack=stack,
                    source_path=source_path,
                )
                continue
            if entry.include_module is not None:
                if entry.include_module not in urlconfs:
                    gaps.append(
                        EndpointGap(
                            message=(
                                f"include('{entry.include_module}') did not resolve to "
                                "a module with urlpatterns"
                            ),
                            source_file=_relative(source_path, project_dir),
                            source_line=entry.line or None,
                        )
                    )
                    continue
                self._walk(
                    urlconfs,
                    entry.include_module,
                    join_paths(prefix, entry.pattern),
                    endpoints,
                    gaps,
                    reached,
                    project_dir,
                    stack=stack,
                )
                continue
            path = join_paths(prefix, canonical_path(entry.pattern))
            node = EndpointNode(
                methods=(),
                path=path,
                handler=entry.view,
                framework=self.framework,
                source_file=_relative(source_path, project_dir),
                source_line=entry.line,
                confidence=Confidence.MEDIUM if entry.regex else Confidence.HIGH,
            )
            endpoints.setdefault(
                (node.methods, node.path, node.handler or "", node.source_file, node.source_line),
                node,
            )


def _relative(path: Path, project_dir: Path) -> str:
    try:
        return path.resolve().relative_to(project_dir).as_posix()
    except ValueError:
        return path.name


def _root_urlconf(tree: ast.Module) -> str | None:
    for node in module_body(tree):
        targets: list[ast.expr] = []
        value: ast.expr | None = None
        if isinstance(node, ast.Assign):
            targets = list(node.targets)
            value = node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets = [node.target]
            value = node.value
        for target in targets:
            if isinstance(target, ast.Name) and target.id == "ROOT_URLCONF":
                literal = string_literal(value)
                if literal:
                    return literal
    return None


def _analyze_urlconf(module: str, path: Path, tree: ast.Module) -> _UrlConf | None:
    conf = _UrlConf(module=module, path=path)
    found = False
    for node in module_body(tree):
        for value, line in _urlpattern_values(node):
            found = True
            conf.entries.extend(_entries_from_expr(value, conf, line))
    return conf if found else None


def _urlpattern_values(node: ast.stmt) -> list[tuple[ast.expr, int]]:
    values: list[tuple[ast.expr, int]] = []
    if isinstance(node, ast.Assign) and any(
        isinstance(target, ast.Name) and target.id == "urlpatterns" for target in node.targets
    ):
        values.append((node.value, node.lineno))
    elif isinstance(node, ast.AnnAssign) and node.value is not None:
        if isinstance(node.target, ast.Name) and node.target.id == "urlpatterns":
            values.append((node.value, node.lineno))
    elif isinstance(node, ast.AugAssign):
        if isinstance(node.target, ast.Name) and node.target.id == "urlpatterns":
            values.append((node.value, node.lineno))
    return values


def _entries_from_expr(value: ast.expr, conf: _UrlConf, line: int) -> list[_UrlEntry]:
    if isinstance(value, ast.BinOp) and isinstance(value.op, ast.Add):
        return _entries_from_expr(value.left, conf, line) + _entries_from_expr(value.right, conf, line)
    if isinstance(value, (ast.List, ast.Tuple)):
        entries: list[_UrlEntry] = []
        for element in value.elts:
            entries.extend(_entry_from_element(element, conf))
        return entries
    conf.gaps.append(("urlpatterns is not a literal list", line))
    return []


def _entry_from_element(element: ast.expr, conf: _UrlConf) -> list[_UrlEntry]:
    if not isinstance(element, ast.Call):
        conf.gaps.append(
            (f"unsupported urlpatterns entry: {ast.unparse(element)}", getattr(element, "lineno", 0))
        )
        return []
    name = element.func.attr if isinstance(element.func, ast.Attribute) else getattr(element.func, "id", None)
    if name in _INCLUDE_CALLS:
        return _include_entry(element, "", conf)
    if name in _URLPATTERN_CALLS:
        return _pattern_entry(element, conf)
    conf.gaps.append(
        (f"unsupported urlpatterns entry: {ast.unparse(element)}", element.lineno)
    )
    return []


def _pattern_entry(call: ast.Call, conf: _UrlConf) -> list[_UrlEntry]:
    name = call.func.attr if isinstance(call.func, ast.Attribute) else getattr(call.func, "id", None)
    regex = name == "re_path"
    pattern = string_literal(call.args[0]) if call.args else None
    if pattern is None:
        conf.gaps.append(
            (f"route pattern is not a string literal on {ast.unparse(call.func)}", call.lineno)
        )
        return []
    if len(call.args) < 2:
        conf.gaps.append(("route has no view", call.lineno))
        return []
    view_expr = call.args[1]
    if isinstance(view_expr, ast.Call):
        view_name = view_expr.func.attr if isinstance(view_expr.func, ast.Attribute) else getattr(view_expr.func, "id", None)
        if view_name in _INCLUDE_CALLS:
            return _include_entry(view_expr, pattern, conf)
    return [
        _UrlEntry(
            pattern=pattern,
            line=call.lineno,
            view=ast.unparse(view_expr),
            regex=regex,
        )
    ]


def _include_entry(call: ast.Call, pattern: str, conf: _UrlConf) -> list[_UrlEntry]:
    if not call.args:
        conf.gaps.append(("include() has no argument", call.lineno))
        return []
    argument = call.args[0]
    module = string_literal(argument)
    if module is not None:
        return [
            _UrlEntry(
                pattern=pattern,
                line=call.lineno,
                include_module=module,
            )
        ]
    if isinstance(argument, (ast.Tuple, ast.List)) and argument.elts:
        first = argument.elts[0]
        module = string_literal(first)
        if module is not None:
            return [
                _UrlEntry(
                    pattern=pattern,
                    line=call.lineno,
                    include_module=module,
                )
            ]
        inline = _entries_from_expr(first, conf, call.lineno)
        if inline:
            return [
                _UrlEntry(
                    pattern=pattern,
                    line=call.lineno,
                    inline=tuple(inline),
                )
            ]
    conf.gaps.append(
        (
            "include() target is not a module string or pattern list "
            f"({ast.unparse(argument)})",
            call.lineno,
        )
    )
    return []
