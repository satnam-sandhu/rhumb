"""Wave 0 regression: monorepo detection picks the right package roots."""

from __future__ import annotations

from pathlib import Path

from rhumb.framework import detect_all_frameworks


def _package(path: Path, body: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")


def test_nested_packages_are_detected_with_relative_roots(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _package(repo / "package.json", '{"name":"root","dependencies":{"react-router":"7.0.0"}}\n')
    _package(
        repo / "apps" / "web" / "package.json",
        '{"name":"web","dependencies":{"@tanstack/react-router":"1.0.0"}}\n',
    )
    _package(repo / "packages" / "ui" / "package.json", '{"name":"ui","dependencies":{"react":"18.0.0"}}\n')

    detections = detect_all_frameworks(repo)

    assert [(d.root, d.framework) for d in detections] == [
        ("apps/web", "tanstack-router"),
        ("repo", "react-router"),
    ]


def test_packages_without_a_framework_are_skipped(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _package(repo / "package.json", '{"name":"root","dependencies":{"react-router":"7.0.0"}}\n')
    _package(repo / "packages" / "ui" / "package.json", '{"name":"ui","dependencies":{}}\n')

    detections = detect_all_frameworks(repo)

    assert [d.root for d in detections] == ["repo"]


def test_root_package_keeps_scan_dir_name(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _package(repo / "package.json", '{"name":"root","dependencies":{"expo-router":"4.0.0"}}\n')

    detections = detect_all_frameworks(repo)

    assert len(detections) == 1
    assert detections[0].root == "repo"
    assert detections[0].framework == "expo-router"
