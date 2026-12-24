from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Iterator, Sequence

#: Directories pruned during every source walk. `analysis.py` scans with this,
#: so an unlisted build output becomes project source: locate indexes every
#: corpus file as a `file` document, and the cache manifest churns on artifacts.
#: Keep framework-agnostic generated directories here; `.storybook`, `.github`,
#: and other dot-dirs holding real code are deliberately not listed.
SKIP_DIRS = {
    "node_modules",
    "dist",
    "build",
    ".git",
    ".venv",
    "graphify-out",
    # Bundler/framework output and caches.
    ".next",
    ".nuxt",
    ".output",
    ".svelte-kit",
    ".astro",
    ".angular",
    ".expo",
    ".tanstack",
    ".vercel",
    ".cache",
    ".turbo",
    ".vite",
    ".parcel-cache",
    ".rollup.cache",
    ".yarn",
    # Conventional non-dot outputs.
    "coverage",
    "storybook-static",
    "venv",
    "out",  # Next.js static export
    # Python environment/cache outputs (endpoint extraction scans `.py`).
    ".tox",
    ".nox",
    ".eggs",
    "__pycache__",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    "htmlcov",
}

CODE_EXTENSIONS = {
    ".ts",
    ".tsx",
    ".js",
    ".jsx",
    ".mjs",
    ".cjs",
    ".vue",
    ".svelte",
    ".json",
}


@dataclass(frozen=True)
class FrameworkDetection:
    framework: str
    routing_style: str
    confidence: str
    signals: list[str] = field(default_factory=list)
    root: str | None = None
    package_name: str | None = None


def resolve_project_dir(scan_root: Path, project_root: str | None) -> Path:
    """Map a FrameworkDetection.root back to an absolute project directory."""
    if not project_root or project_root == scan_root.name:
        return scan_root
    return scan_root / project_root


def project_root_for_file(
    scan_root: Path,
    detections: Sequence[FrameworkDetection],
    file: Path | str,
) -> Path | None:
    """Deepest detected project directory containing ``file``, or ``None``.

    ``FrameworkDetection.root`` is the directory *name* for the scan root itself,
    never ``"."``, so matching goes through :func:`resolve_project_dir` rather
    than string prefixes. Returns an absolute directory — callers that need the
    envelope form (``"."`` for the scan root) must map it themselves.
    """
    # `resolve()` dereferences every path, which on Windows costs a syscall per
    # file and dominated the event scan on a real 450-file repo. Corpus paths and
    # detection roots are already absolute, so normalize lexically instead.
    resolved = Path(os.path.abspath(file))
    root = Path(os.path.abspath(scan_root))
    best: Path | None = None
    for detection in detections:
        directory = Path(os.path.abspath(resolve_project_dir(root, detection.root)))
        if not resolved.is_relative_to(directory):
            continue
        if best is None or len(directory.parts) > len(best.parts):
            best = directory
    return best


def iter_files(root: Path, *, extra_skip: Iterable[str] = ()) -> Iterator[Path]:
    """Walk ``root`` yielding files, pruning skipped directories.

    ``Path.rglob`` descends into ``node_modules``/``dist`` and only afterwards
    lets callers discard those paths, which costs tens of seconds on a real
    frontend repo. Pruning during the walk yields the same file set (for any
    root that is not itself inside a skipped directory) at a fraction of the
    cost. Order is deterministic: directories and files are sorted per level.
    """
    skip = set(SKIP_DIRS)
    skip.update(extra_skip)
    resolved = root.resolve()
    for dirpath, dirnames, filenames in os.walk(resolved):
        dirnames[:] = sorted(name for name in dirnames if name not in skip)
        for name in sorted(filenames):
            candidate = Path(dirpath) / name
            if candidate.is_symlink():
                try:
                    if not candidate.resolve().is_relative_to(resolved):
                        continue
                except OSError:
                    continue
            yield candidate


def detect_all_frameworks(project_path: Path) -> list[FrameworkDetection]:
    """Detect frameworks across a repo, including monorepo subpackages."""
    root = project_path.resolve()
    package_files = _find_package_json_files(root)

    if not package_files:
        return []

    detected: list[FrameworkDetection] = []
    for package_json in package_files:
        candidate = _detect_from_package(package_json, root)
        if candidate.framework != "unknown":
            detected.append(candidate)

    return sorted(detected, key=lambda item: (item.root or "", item.framework))


def _find_package_json_files(root: Path) -> list[Path]:
    found: list[Path] = []
    for path in iter_files(root):
        if path.name != "package.json":
            continue
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        found.append(path)
    return sorted(found)


def _detect_from_package(package_json: Path, scan_root: Path) -> FrameworkDetection:
    package_data = json.loads(package_json.read_text(encoding="utf-8"))
    deps = {**package_data.get("dependencies", {}), **package_data.get("devDependencies", {})}
    package_name = package_data.get("name")
    project_root = package_json.parent
    rel_root = project_root.relative_to(scan_root).as_posix()
    if rel_root == ".":
        rel_root = scan_root.name

    signals: list[str] = []
    has_app_dir = _has_routing_dir(project_root, "app")
    has_pages_dir = _has_routing_dir(project_root, "pages")
    has_angular_json = (project_root / "angular.json").is_file() or (scan_root / "angular.json").is_file()

    def result(**kwargs: object) -> FrameworkDetection:
        return FrameworkDetection(
            package_name=package_name if isinstance(package_name, str) else None,
            root=rel_root,
            signals=signals,
            **kwargs,
        )

    if "expo-router" in deps:
        signals.append("dependency: expo-router")
        if has_app_dir:
            signals.append("directory: app/")
        return result(
            framework="expo-router",
            routing_style="file-based",
            confidence="high" if has_app_dir else "medium",
        )

    if "next" in deps:
        signals.append("dependency: next")
        if (project_root / "app").is_dir():
            signals.append("directory: app/")
        elif (project_root / "src" / "app").is_dir():
            signals.append("directory: src/app/")
        elif (project_root / "pages").is_dir():
            signals.append("directory: pages/")
        elif (project_root / "src" / "pages").is_dir():
            signals.append("directory: src/pages/")
        return result(
            framework="next",
            routing_style="file-based",
            confidence="high" if (has_app_dir or has_pages_dir) else "medium",
        )

    if has_angular_json or "@angular/router" in deps:
        if has_angular_json:
            signals.append("file: angular.json")
        if "@angular/router" in deps:
            signals.append("dependency: @angular/router")
        return result(
            framework="angular",
            routing_style="config",
            confidence="high",
        )

    if "vue-router" in deps:
        signals.append("dependency: vue-router")
        return result(
            framework="vue-router",
            routing_style="config",
            confidence="high",
        )

    if "@sveltejs/kit" in deps:
        signals.append("dependency: @sveltejs/kit")
        return result(
            framework="sveltekit",
            routing_style="file-based",
            confidence="high" if (project_root / "src" / "routes").is_dir() else "medium",
        )

    if "@remix-run/react" in deps or "@remix-run/node" in deps:
        signals.append("dependency: remix")
        return result(
            framework="remix",
            routing_style="file-based",
            confidence="high",
        )

    if "@tanstack/react-router" in deps:
        signals.append("dependency: @tanstack/react-router")
        if (project_root / "src" / "routes").is_dir():
            signals.append("directory: src/routes/")
        if (project_root / "src" / "routeTree.gen.ts").is_file():
            signals.append("file: src/routeTree.gen.ts")
        return result(
            framework="tanstack-router",
            routing_style="file-based",
            confidence="high"
            if (project_root / "src" / "routes").is_dir()
            else "medium",
        )

    if "react-router-dom" in deps or "react-router" in deps:
        dep = "react-router-dom" if "react-router-dom" in deps else "react-router"
        signals.append(f"dependency: {dep}")
        return result(
            framework="react-router",
            routing_style="config",
            confidence="high",
        )

    if "react" in deps and "vite" in deps:
        signals.append("dependency: vite + react")
        if any(key.startswith("@tauri-apps/") for key in deps):
            signals.append("platform: tauri")
        return result(
            framework="vite-react",
            routing_style="single-page",
            confidence="medium",
        )

    signals.append("no router dependency matched")
    return result(
        framework="unknown",
        routing_style="unknown",
        confidence="low",
    )


def _has_routing_dir(project_root: Path, name: str) -> bool:
    return (project_root / name).is_dir() or (project_root / "src" / name).is_dir()


def format_projects(detections: list[FrameworkDetection]) -> str:
    if not detections:
        return "Projects found: 0\nNo known frontend projects detected."

    total = len(detections)
    blocks = [_format_project_block(index, total, detection) for index, detection in enumerate(detections, start=1)]
    return f"Projects found: {total}\n\n" + "\n\n".join(blocks)


def _format_project_block(index: int, total: int, detection: FrameworkDetection) -> str:
    title = detection.package_name or detection.root or f"project-{index}"
    lines = [
        "=" * 60,
        f"Project {index}/{total}: {title}",
        "=" * 60,
        f"Path:       {detection.root}",
    ]
    if detection.package_name and detection.package_name != title:
        lines.append(f"Package:    {detection.package_name}")
    lines.extend(
        [
            f"Framework:  {detection.framework}",
            f"Routing:    {detection.routing_style}",
            f"Confidence: {detection.confidence}",
        ]
    )
    if detection.signals:
        lines.append("Signals:")
        lines.extend(f"  - {signal}" for signal in detection.signals)
    return "\n".join(lines)


def format_framework(detection: FrameworkDetection) -> str:
    return format_projects([detection])
