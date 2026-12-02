"""Orchestration for Python endpoint extraction.

Detection → per-project file assignment → per-framework plugin → JSON envelope.
This is the only place that turns graphs into the CLI payload; plugins never
format output.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Sequence

from rhumb.endpoints.detect import PythonProject, detect_python_projects
from rhumb.endpoints.registry import get_endpoint_extractor
from rhumb.endpoints.types import EndpointGap, EndpointGraph
from rhumb.framework import iter_files


def extract_endpoints(path: str | Path) -> dict[str, Any]:
    """Extract Python HTTP endpoints from every detected backend project.

    Returns ``{"projects": [{"framework", "root", "endpoints", "gaps", "meta"}]}``.
    Raises ``ValueError`` when no Python backend project is detected — the same
    convention as ``--journey`` for an empty frontend.
    """
    scan_root = Path(path).resolve()
    projects = detect_python_projects(scan_root)
    if not projects:
        raise ValueError(f"No Python backend projects detected in: {path}")

    files = [
        candidate
        for candidate in iter_files(scan_root)
        if candidate.suffix.lower() == ".py"
    ]
    by_root = _assign_files(projects, files)

    graphs: list[EndpointGraph] = []
    for project in sorted(projects, key=lambda item: item.root.as_posix()):
        project_files = by_root.get(project.root, [])
        if not project_files:
            continue
        for framework in project.frameworks:
            extractor = get_endpoint_extractor(framework)
            if extractor is None:
                graphs.append(
                    EndpointGraph(
                        framework=framework,
                        project_root=project.root,
                        gaps=(
                            EndpointGap(
                                message=(
                                    f"no endpoint extractor is registered for "
                                    f"'{framework}'"
                                ),
                            ),
                        ),
                    )
                )
                continue
            graphs.append(extractor.extract(project.root, project_files))

    if not graphs:
        raise ValueError(
            f"No Python source files found under detected backend projects in: {path}"
        )

    return {
        "projects": [
            graph.to_dict(_root_label(graph.project_root, scan_root))
            for graph in graphs
        ]
    }


def _assign_files(
    projects: Sequence[PythonProject],
    files: Sequence[Path],
) -> dict[Path, list[Path]]:
    """Assign each ``.py`` file to the deepest detected project root."""
    roots = sorted({project.root.resolve() for project in projects})
    assigned: dict[Path, list[Path]] = {root: [] for root in roots}
    for path in files:
        resolved = path.resolve()
        owners = [root for root in roots if resolved.is_relative_to(root)]
        if not owners:
            continue
        owner = max(owners, key=lambda root: len(root.parts))
        assigned[owner].append(path)
    return assigned


def _root_label(project_root: Path, scan_root: Path) -> str:
    try:
        relative = project_root.resolve().relative_to(scan_root)
    except ValueError:
        relative = project_root
    as_posix = relative.as_posix()
    return as_posix if as_posix not in {"", "."} else "."
