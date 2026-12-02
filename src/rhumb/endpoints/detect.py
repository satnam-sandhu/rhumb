"""Detect Python backend projects and their frameworks from manifests.

``framework.py`` only understands ``package.json``; backend projects are found
here without touching the frontend detection path. Dependency declarations are
the primary signal; a project with no manifest falls back to import scanning so
a bare checkout still works. Detection never imports or executes the project.
"""

from __future__ import annotations

import ast
import configparser
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Sequence

from rhumb.endpoints.python_source import parse_python
from rhumb.framework import iter_files

#: Ordered by specificity: a project listing both FastAPI and Flask yields both.
FRAMEWORK_DEPS: tuple[tuple[str, frozenset[str]], ...] = (
    ("fastapi", frozenset({"fastapi"})),
    ("flask", frozenset({"flask"})),
    ("django", frozenset({"django", "djangorestframework", "django-rest-framework"})),
)

#: Import roots that count as a framework signal when no manifest is conclusive.
FRAMEWORK_IMPORTS: tuple[tuple[str, str], ...] = (
    ("fastapi", "fastapi"),
    ("flask", "flask"),
    ("django", "django"),
)

_MANIFEST_NAMES = {"pyproject.toml", "Pipfile", "setup.py", "setup.cfg"}
_DEP_NAME = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)")


@dataclass(frozen=True)
class PythonProject:
    """One detected backend root and the frameworks it declares."""

    root: Path
    frameworks: tuple[str, ...]
    signals: tuple[str, ...] = ()


def detect_python_projects(scan_root: Path) -> list[PythonProject]:
    """Find every backend project under ``scan_root`` (monorepo-aware)."""
    scan_root = scan_root.resolve()
    manifests = _manifest_files(scan_root)

    roots: dict[Path, tuple[list[str], list[str]]] = {}
    for manifest in manifests:
        names = _dependency_names(manifest)
        if not names:
            continue
        frameworks, signals = _frameworks_for(names, manifest, scan_root)
        if not frameworks:
            continue
        entry = roots.setdefault(manifest.parent.resolve(), ([], []))
        for framework in frameworks:
            if framework not in entry[0]:
                entry[0].append(framework)
        entry[1].extend(signals)

    projects = [
        PythonProject(root=root, frameworks=tuple(frameworks), signals=tuple(signals))
        for root, (frameworks, signals) in roots.items()
    ]

    if not projects:
        projects = _detect_from_imports(scan_root)
    return sorted(projects, key=lambda project: project.root.as_posix())


def _manifest_files(scan_root: Path) -> list[Path]:
    found: list[Path] = []
    for path in iter_files(scan_root):
        name = path.name
        if name in _MANIFEST_NAMES or (name.startswith("requirements") and name.endswith(".txt")):
            found.append(path)
    return found


def _dependency_names(manifest: Path) -> set[str]:
    try:
        if manifest.name == "pyproject.toml":
            return _pyproject_dependencies(manifest)
        if manifest.name == "Pipfile":
            return _pipfile_dependencies(manifest)
        if manifest.name == "setup.py":
            return _setup_py_dependencies(manifest)
        if manifest.name == "setup.cfg":
            return _setup_cfg_dependencies(manifest)
        if manifest.name.startswith("requirements") and manifest.name.endswith(".txt"):
            return _requirements_dependencies(manifest)
    except (OSError, ValueError, tomllib.TOMLDecodeError, configparser.Error):
        return set()
    return set()


def _distribution_name(requirement: str) -> str | None:
    match = _DEP_NAME.match(requirement)
    if not match:
        return None
    return match.group(1).lower().replace("_", "-")


def _pyproject_dependencies(manifest: Path) -> set[str]:
    data = tomllib.loads(manifest.read_text(encoding="utf-8"))
    names: set[str] = set()
    project = data.get("project") or {}
    for requirement in project.get("dependencies") or ():
        if isinstance(requirement, str):
            name = _distribution_name(requirement)
            if name:
                names.add(name)
    poetry = (data.get("tool") or {}).get("poetry") or {}
    for key in (poetry.get("dependencies") or {}):
        names.add(str(key).lower().replace("_", "-"))
    return names


def _pipfile_dependencies(manifest: Path) -> set[str]:
    data = tomllib.loads(manifest.read_text(encoding="utf-8"))
    packages = data.get("packages") or {}
    return {str(key).lower().replace("_", "-") for key in packages}


def _requirements_dependencies(manifest: Path) -> set[str]:
    names: set[str] = set()
    for line in manifest.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith(("#", "-", "git+", "http:")):
            continue
        name = _distribution_name(stripped)
        if name:
            names.add(name)
    return names


def _setup_cfg_dependencies(manifest: Path) -> set[str]:
    parser = configparser.ConfigParser()
    parser.read(manifest, encoding="utf-8")
    raw = parser.get("options", "install_requires", fallback="")
    names: set[str] = set()
    for line in raw.splitlines():
        name = _distribution_name(line)
        if name:
            names.add(name)
    return names


def _setup_py_dependencies(manifest: Path) -> set[str]:
    result = parse_python(manifest)
    if not result.ok or result.tree is None:
        return set()
    names: set[str] = set()
    for node in ast.walk(result.tree):
        if not isinstance(node, ast.Call):
            continue
        for keyword in node.keywords:
            if keyword.arg != "install_requires" or not isinstance(keyword.value, (ast.List, ast.Tuple)):
                continue
            for element in keyword.value.elts:
                if isinstance(element, ast.Constant) and isinstance(element.value, str):
                    name = _distribution_name(element.value)
                    if name:
                        names.add(name)
    return names


def _frameworks_for(
    names: Iterable[str],
    manifest: Path,
    scan_root: Path,
) -> tuple[list[str], list[str]]:
    lowered = set(names)
    frameworks: list[str] = []
    signals: list[str] = []
    for framework, dependencies in FRAMEWORK_DEPS:
        matched = sorted(lowered & dependencies)
        if matched:
            frameworks.append(framework)
            relative = manifest.relative_to(scan_root).as_posix()
            signals.extend(f"dependency:{name} ({relative})" for name in matched)
    return frameworks, signals


def _detect_from_imports(scan_root: Path) -> list[PythonProject]:
    """Manifest-free fallback: scan import statements once."""
    found: dict[str, list[str]] = {}
    for path in iter_files(scan_root):
        if path.suffix.lower() != ".py":
            continue
        result = parse_python(path)
        if not result.ok or result.tree is None:
            continue
        for node in ast.walk(result.tree):
            modules: Sequence[str] = ()
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                modules = [node.module]
            for module in modules:
                root = module.split(".")[0]
                for framework, import_root in FRAMEWORK_IMPORTS:
                    if root == import_root:
                        found.setdefault(framework, [])
                        relative = path.relative_to(scan_root).as_posix()
                        signal = f"import:{module} ({relative})"
                        if signal not in found[framework]:
                            found[framework].append(signal)
    if not found:
        return []
    frameworks = [framework for framework, _ in FRAMEWORK_IMPORTS if framework in found]
    signals = tuple(signal for framework in frameworks for signal in found[framework])
    return [PythonProject(root=scan_root, frameworks=tuple(frameworks), signals=signals)]
