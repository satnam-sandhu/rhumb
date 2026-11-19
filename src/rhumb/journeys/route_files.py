"""File ↔ route mapping shared by every framework plugin and the event linker.

``build_file_route_index`` / ``from_path_for_file`` were born in the React Router
plugin and imported from there by TanStack and Expo, which worked but made the
React Router module a de-facto shared library. They live here now so the event
graph can reuse them without importing a plugin.

``page_file_for_route`` is the conservative page-file derivation used by event →
route linking (Wave 2). It never returns a path that does not exist: a guessed
page file would let a caller label a link ``high`` confidence while pointing at a
file that was never parsed.
"""

from __future__ import annotations

from pathlib import Path

from rhumb.journeys.types import Confidence, RouteNode, RouteSource

#: Suffixes that can hold a page component.
SOURCE_SUFFIXES = (".tsx", ".ts", ".jsx", ".js", ".mjs", ".cjs", ".vue", ".svelte")

#: Files that configure routing rather than render a page.
ROUTE_CONFIG_MARKERS = ("routeTree.gen", "tsr.config", "__virtual", "routeTree")


def build_file_route_index(
    routes: list[RouteNode] | tuple[RouteNode, ...],
) -> dict[str, list[str]]:
    """Map source files (page component or layout) → route url_paths."""
    index: dict[str, list[str]] = {}
    for route in routes:
        for key in (route.component, route.layout):
            if not key:
                continue
            index.setdefault(key, []).append(route.url_path)
    return index


def from_path_for_file(source_file: str, file_routes: dict[str, list[str]]) -> str | None:
    """Single owning route for a file; None if shared layout / unknown."""
    paths = file_routes.get(source_file)
    if not paths:
        return None
    unique = list(dict.fromkeys(paths))
    if len(unique) == 1:
        return unique[0]
    return None


def is_route_config_file(path: str) -> bool:
    """True for generated route trees and router config/serialization modules."""
    name = Path(path).name
    return any(marker in name for marker in ROUTE_CONFIG_MARKERS)


def page_file_for_route(
    route: RouteNode,
    project_dir: Path,
) -> tuple[str | None, Confidence]:
    """Best page file for ``route``, with the confidence that derivation earns.

    * a component that is a real file under the project → ``high``
    * a filesystem route's own source file (TanStack/Expo) → ``high``
    * anything else → ``None``; a bare component identifier is not a page file
      (stem matching is a *link* method, not a page file, and needs the file
      index, which the caller already has).
    """
    component = route.component
    if component and component.endswith(SOURCE_SUFFIXES) and (project_dir / component).is_file():
        return component, Confidence.HIGH

    source_file = route.source_file
    if (
        route.source is RouteSource.FILESYSTEM
        and source_file
        and source_file.endswith(SOURCE_SUFFIXES)
        and not is_route_config_file(source_file)
        and (project_dir / source_file).is_file()
    ):
        return source_file, Confidence.HIGH

    return None, Confidence.LOW
