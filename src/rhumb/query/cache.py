"""Per-project query cache: extracted metadata + optional vectors only.

No source bodies and no query text are ever written here. The cache is an
optimisation: a miss, a corrupt file, a stale manifest, or a lock held by another
process must all degrade to "rebuild", never to a wrong answer.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Mapping, Sequence

from rhumb._version import __version__
from rhumb.query.documents import Document

CACHE_SCHEMA = 2
#: Bump whenever document/symbol/event metadata changes shape or content.
BUILDER_VERSION = "3"
LOCK_STALE_SECONDS = 600


def stat_cache_enabled() -> bool:
    """Escape hatch: force content hashing even when size/mtime look unchanged."""
    return os.environ.get("RHUMB_NO_STAT_CACHE", "").lower() not in {
        "1",
        "true",
        "yes",
    }


def cache_root() -> Path:
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA")
        root = Path(base) if base else Path.home() / "AppData" / "Local"
        return root / "rhumb" / "cache"
    base = os.environ.get("XDG_CACHE_HOME")
    root = Path(base) if base else Path.home() / ".cache"
    return root / "rhumb" / "cache"


def project_hash(scan_root: Path, project_root: str) -> str:
    raw = f"{scan_root.resolve()}|{project_root}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def cache_key(
    *,
    model: Mapping[str, str] | None,
    event_calls: Sequence[str],
    settings: str,
) -> str:
    """Identity of everything that can change the cached payload.

    `event_calls` and corpus settings are part of the key so two alternating
    invocations cannot overwrite each other's cache.
    """
    material = {
        "schema": CACHE_SCHEMA,
        "builder_version": BUILDER_VERSION,
        "rhumb_version": __version__,
        "model": dict(model) if model else None,
        "event_calls": sorted(event_calls),
        "settings": settings,
    }
    raw = json.dumps(material, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def stat_manifest(files: Sequence[Path], root: Path) -> dict[str, Any]:
    """Cheap (size, mtime, ctime) manifest used as the cache fast path.

    The semantic plan allows this fast path; any stat change falls back to the
    content-hash manifest. `RHUMB_NO_STAT_CACHE=1` disables it for callers that
    cannot tolerate the same-size/same-mtime edge case.
    """
    entries: dict[str, dict[str, Any]] = {}
    root_resolved = root.resolve()
    for path in sorted(files):
        try:
            stat = path.stat()
            resolved = path if path.is_absolute() else path.resolve()
            relative = resolved.relative_to(root_resolved).as_posix()
        except (OSError, ValueError):
            continue
        entries[relative] = {
            "size": stat.st_size,
            "mtime_ns": stat.st_mtime_ns,
            "ctime_ns": stat.st_ctime_ns,
        }
    digest = hashlib.sha256(
        json.dumps(
            sorted(
                (name, item["size"], item["mtime_ns"], item["ctime_ns"])
                for name, item in entries.items()
            ),
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    return {"files": entries, "hash": digest}


def file_manifest(files: Sequence[Path], root: Path) -> dict[str, Any]:
    """Content-hash manifest for one project; `root` is the project directory."""
    entries: dict[str, dict[str, Any]] = {}
    root_resolved = root.resolve()
    for path in sorted(files):
        resolved = path if path.is_absolute() else path.resolve()
        try:
            relative = resolved.relative_to(root_resolved).as_posix()
            data = path.read_bytes()
        except (OSError, ValueError):
            continue
        entries[relative] = {
            "size": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
        }
    digest = hashlib.sha256(
        json.dumps(
            sorted((name, item["size"], item["sha256"]) for name, item in entries.items()),
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    return {"files": entries, "hash": digest}


def _path(project_key: str, key: str) -> Path:
    return cache_root() / project_key / f"{key}.json"


def load(
    *,
    project_key: str,
    key: str,
    manifest_hash: str | None = None,
    stat_hash: str | None = None,
    project_root: str,
) -> dict[str, Any] | None:
    """Return a validated payload, or None to rebuild.

    Accepts on a stat-hash match (fast) or a content-manifest match (authoritative).
    """
    path = _path(project_key, key)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    if payload.get("schema") != CACHE_SCHEMA:
        return None
    if payload.get("builder_version") != BUILDER_VERSION:
        return None
    if payload.get("rhumb_version") != __version__:
        return None
    stat_match = stat_hash is not None and payload.get("stat_hash") == stat_hash
    content_match = (
        manifest_hash is not None
        and (payload.get("manifest") or {}).get("hash") == manifest_hash
    )
    if not (stat_match or content_match):
        return None
    # Never trust a copied cache to attribute documents to a different project.
    if payload.get("project_root") != project_root:
        return None
    documents = payload.get("documents")
    if documents is not None:
        if not isinstance(documents, list):
            return None
        try:
            payload["documents"] = [Document.from_dict(row) for row in documents]
        except (TypeError, ValueError, KeyError):
            return None
    return payload


def save(
    *,
    project_key: str,
    key: str,
    payload: Mapping[str, Any],
) -> bool:
    """Atomic write under an exclusive lock; returns False when skipped."""
    target = _path(project_key, key)
    directory = target.parent
    try:
        directory.mkdir(parents=True, exist_ok=True)
        if os.name == "posix":
            os.chmod(directory, 0o700)
    except OSError:
        return False

    lock = target.with_suffix(".lock")
    try:
        descriptor = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        try:
            age = time.time() - lock.stat().st_mtime
        except OSError:
            age = 0
        if age <= LOCK_STALE_SECONDS:
            return False
        try:
            lock.unlink()
            descriptor = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except OSError:
            return False
    except OSError:
        return False

    try:
        os.write(descriptor, f"{os.getpid()}\n".encode("ascii"))
        os.close(descriptor)
        body: dict[str, Any] = dict(payload)
        if "documents" in payload:
            body["documents"] = [
                document.to_dict() if isinstance(document, Document) else document
                for document in payload["documents"]
            ]
        scratch = target.with_suffix(".tmp")
        scratch.write_text(
            json.dumps(body, ensure_ascii=False, separators=(",", ":")),
            encoding="utf-8",
        )
        os.replace(scratch, target)
        return True
    except (OSError, TypeError, ValueError):
        return False
    finally:
        try:
            lock.unlink()
        except OSError:
            pass

