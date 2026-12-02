"""Python backend endpoint extraction: FastAPI, Flask, Django, detection, CLI."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from rhumb.cli import main
from rhumb.endpoints import extract_endpoints
from rhumb.endpoints.detect import detect_python_projects


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def write_fastapi_app(root: Path) -> Path:
    app = root / "backend"
    _write(
        app / "pyproject.toml",
        '[project]\nname = "api"\ndependencies = ["fastapi>=0.110", "uvicorn"]\n',
    )
    _write(
        app / "main.py",
        """
from fastapi import FastAPI
from .routes import users

app = FastAPI()

@app.get("/health")
def health():
    return {"ok": True}

app.include_router(users.router, prefix="/api")
""",
    )
    _write(app / "routes" / "__init__.py", "")
    _write(
        app / "routes" / "users.py",
        """
from fastapi import APIRouter

router = APIRouter(prefix="/users")

@router.get("")
def list_users():
    ...

@router.get("/{user_id}")
def get_user(user_id: str):
    ...

@router.post("/")
def create_user():
    ...
""",
    )
    return app


def write_flask_app(root: Path) -> Path:
    app = root / "backend"
    _write(app / "requirements.txt", "flask==3.0.0\n")
    _write(
        app / "app.py",
        """
from flask import Flask
from .items import bp

app = Flask(__name__)
app.register_blueprint(bp, url_prefix="/api")

@app.route("/health")
def health():
    return "ok"
""",
    )
    _write(
        app / "items.py",
        """
from flask import Blueprint

bp = Blueprint("items", __name__, url_prefix="/items")

@bp.get("/")
def list_items():
    return []

@bp.route("/<int:item_id>", methods=["GET", "DELETE"])
def item(item_id):
    return {}
""",
    )
    return app


def write_django_app(root: Path) -> Path:
    app = root / "backend"
    _write(app / "pyproject.toml", '[project]\nname = "site"\ndependencies = ["django>=5"]\n')
    _write(
        app / "project" / "settings.py",
        'ROOT_URLCONF = "project.urls"\n',
    )
    _write(
        app / "project" / "urls.py",
        """
from django.urls import include, path, re_path
from . import views

urlpatterns = [
    path("admin/", views.admin),
    path("users/", include("app.urls")),
    re_path(r"^legacy/(?P<slug>[^/]+)/$", views.legacy),
]
""",
    )
    _write(
        app / "app" / "urls.py",
        """
from django.urls import path
from . import views

urlpatterns = [
    path("", views.index),
    path("<int:pk>/", views.detail),
]
""",
    )
    return app


def _endpoints(payload: dict, framework: str | None = None) -> list[dict]:
    blocks = payload["projects"]
    if framework is not None:
        blocks = [block for block in blocks if block["framework"] == framework]
    return [endpoint for block in blocks for endpoint in block["endpoints"]]


def _gaps(payload: dict) -> list[dict]:
    return [gap for block in payload["projects"] for gap in block["gaps"]]


# --- FastAPI ---------------------------------------------------------------


def test_fastapi_composes_router_prefix_and_mount_prefix(tmp_path: Path) -> None:
    app = write_fastapi_app(tmp_path)
    payload = extract_endpoints(app)

    found = {
        (endpoint["path"], tuple(endpoint["methods"]), endpoint["handler"])
        for endpoint in _endpoints(payload, "fastapi")
    }
    assert ("/health", ("GET",), "health") in found
    assert ("/api/users", ("GET",), "list_users") in found
    assert ("/api/users/{user_id}", ("GET",), "get_user") in found
    assert ("/api/users", ("POST",), "create_user") in found
    assert payload["projects"][0]["root"] == "."
    assert _gaps(payload) == []


def test_fastapi_dynamic_path_is_a_gap_not_a_guessed_route(tmp_path: Path) -> None:
    app = tmp_path / "backend"
    _write(app / "pyproject.toml", '[project]\nname = "x"\ndependencies = ["fastapi"]\n')
    _write(
        app / "main.py",
        """
from fastapi import FastAPI

app = FastAPI()
PREFIX = "/v" + str(1)

@app.get(PREFIX + "/items")
def items():
    ...
""",
    )
    payload = extract_endpoints(app)

    assert _endpoints(payload) == []
    assert any("not a string literal" in gap["message"] for gap in _gaps(payload))


def test_fastapi_unmounted_router_uses_local_prefix_and_reports_a_gap(
    tmp_path: Path,
) -> None:
    app = tmp_path / "backend"
    _write(app / "pyproject.toml", '[project]\nname = "x"\ndependencies = ["fastapi"]\n')
    _write(
        app / "main.py",
        """
from fastapi import APIRouter

router = APIRouter(prefix="/inbox")

@router.get("/items")
def items():
    ...
""",
    )
    payload = extract_endpoints(app)

    endpoints = _endpoints(payload)
    assert [(endpoint["path"], endpoint["confidence"]) for endpoint in endpoints] == [
        ("/inbox/items", "medium")
    ]
    assert any("never mounted" in gap["message"] for gap in _gaps(payload))


def test_fastapi_add_api_route_is_extracted(tmp_path: Path) -> None:
    app = tmp_path / "backend"
    _write(app / "pyproject.toml", '[project]\nname = "x"\ndependencies = ["fastapi"]\n')
    _write(
        app / "main.py",
        """
from fastapi import FastAPI

app = FastAPI()

def handler():
    ...

app.add_api_route("/manual", handler, methods=["PUT"])
""",
    )
    payload = extract_endpoints(app)

    assert [(endpoint["path"], tuple(endpoint["methods"])) for endpoint in _endpoints(payload)] == [
        ("/manual", ("PUT",))
    ]


# --- Flask -----------------------------------------------------------------


def test_flask_blueprint_prefix_and_multi_method_route(tmp_path: Path) -> None:
    app = write_flask_app(tmp_path)
    payload = extract_endpoints(app)

    found = {
        (endpoint["path"], tuple(endpoint["methods"]))
        for endpoint in _endpoints(payload, "flask")
    }
    assert ("/health", ("GET",)) in found
    assert ("/api/items", ("GET",)) in found
    assert ("/api/items/{item_id}", ("DELETE", "GET")) in found


def test_flask_dynamic_mount_prefix_is_a_gap(tmp_path: Path) -> None:
    app = tmp_path / "backend"
    _write(app / "requirements.txt", "Flask\n")
    _write(
        app / "app.py",
        """
from flask import Flask
from .blue import bp

app = Flask(__name__)
app.register_blueprint(bp, url_prefix=PREFIX)
""",
    )
    _write(
        app / "blue.py",
        """
from flask import Blueprint

bp = Blueprint("b", __name__, url_prefix="/b")

@bp.route("/x")
def x():
    ...
""",
    )
    payload = extract_endpoints(app)

    # The mount prefix is unknown, so the endpoint is emitted under the parent
    # prefix with a gap; the router's local prefix is still honoured.
    assert [(endpoint["path"], endpoint["confidence"]) for endpoint in _endpoints(payload)] == [
        ("/b/x", "high")
    ]
    assert any("mount prefix" in gap["message"] for gap in _gaps(payload))


# --- Django ----------------------------------------------------------------


def test_django_follows_includes_and_root_urlconf(tmp_path: Path) -> None:
    app = write_django_app(tmp_path)
    payload = extract_endpoints(app)

    found = {
        (endpoint["path"], endpoint["handler"], endpoint["confidence"])
        for endpoint in _endpoints(payload, "django")
    }
    assert ("/admin", "views.admin", "high") in found
    assert ("/users", "views.index", "high") in found
    assert ("/users/{pk}", "views.detail", "high") in found
    assert ("/legacy/{slug}", "views.legacy", "medium") in found
    # Django encodes no methods at the URL layer.
    assert all(endpoint["methods"] == [] for endpoint in _endpoints(payload, "django"))
    assert payload["projects"][0]["meta"]["root_urlconf"] == "project.urls"


def test_django_unreachable_urlconf_is_reported(tmp_path: Path) -> None:
    app = tmp_path / "backend"
    _write(app / "pyproject.toml", '[project]\nname = "site"\ndependencies = ["django"]\n')
    _write(
        app / "project" / "settings.py",
        'ROOT_URLCONF = "project.urls"\n',
    )
    _write(
        app / "project" / "urls.py",
        """
from django.urls import path
urlpatterns = [path("", lambda request: None)]
""",
    )
    _write(
        app / "orphan" / "urls.py",
        """
from django.urls import path
urlpatterns = [path("orphan/", lambda request: None)]
""",
    )
    payload = extract_endpoints(app)

    assert [endpoint["path"] for endpoint in _endpoints(payload)] == ["/"]
    assert any("not reachable from ROOT_URLCONF" in gap["message"] for gap in _gaps(payload))


def test_django_drf_router_urls_is_a_gap(tmp_path: Path) -> None:
    app = tmp_path / "backend"
    _write(app / "pyproject.toml", '[project]\nname = "site"\ndependencies = ["django"]\n')
    _write(
        app / "project" / "urls.py",
        """
from django.urls import include, path
from rest_framework import routers

router = routers.DefaultRouter()

urlpatterns = [
    path("api/", include(router.urls)),
]
""",
    )
    payload = extract_endpoints(app)

    assert _endpoints(payload) == []
    assert any("include() target" in gap["message"] for gap in _gaps(payload))


# --- detection / orchestration ---------------------------------------------


def test_manifest_detection_and_monorepo_project_roots(tmp_path: Path) -> None:
    write_fastapi_app(tmp_path)
    flask_root = tmp_path / "service-b"
    _write(flask_root / "requirements.txt", "flask\n")
    _write(
        flask_root / "app.py",
        """
from flask import Flask
app = Flask(__name__)

@app.get("/ping")
def ping():
    return "pong"
""",
    )

    projects = detect_python_projects(tmp_path)
    frameworks = {(project.root.name, project.frameworks) for project in projects}
    assert ("backend", ("fastapi",)) in frameworks
    assert ("service-b", ("flask",)) in frameworks

    payload = extract_endpoints(tmp_path)
    roots = {(project["root"], project["framework"]) for project in payload["projects"]}
    assert roots == {("backend", "fastapi"), ("service-b", "flask")}


def test_import_fallback_when_no_manifest(tmp_path: Path) -> None:
    app = tmp_path / "backend"
    _write(
        app / "main.py",
        """
import fastapi

app = fastapi.FastAPI()

@app.get("/x")
def x():
    ...
""",
    )
    payload = extract_endpoints(app)

    assert payload["projects"][0]["framework"] == "fastapi"
    assert [endpoint["path"] for endpoint in _endpoints(payload)] == ["/x"]


def test_unparseable_file_becomes_a_gap_and_does_not_abort(tmp_path: Path) -> None:
    app = tmp_path / "backend"
    _write(app / "pyproject.toml", '[project]\nname = "x"\ndependencies = ["fastapi"]\n')
    _write(
        app / "main.py",
        """
from fastapi import FastAPI

app = FastAPI()

@app.get("/ok")
def ok():
    ...
""",
    )
    _write(app / "broken.py", "def broken(:\n    pass\n")

    payload = extract_endpoints(app)

    assert [endpoint["path"] for endpoint in _endpoints(payload)] == ["/ok"]
    assert any("syntax error" in gap["message"] for gap in _gaps(payload))


def test_vendored_python_directories_are_not_scanned(tmp_path: Path) -> None:
    app = write_fastapi_app(tmp_path)
    _write(
        app / "venv" / "lib" / "leak.py",
        """
from fastapi import FastAPI

leaked = FastAPI()

@leaked.get("/leaked")
def leaked_route():
    ...
""",
    )
    payload = extract_endpoints(app)

    assert all(endpoint["path"] != "/leaked" for endpoint in _endpoints(payload))


def test_no_python_backend_reports_an_error(tmp_path: Path) -> None:
    _write(tmp_path / "README.md", "# docs only\n")

    with pytest.raises(ValueError, match="No Python backend"):
        extract_endpoints(tmp_path)


# --- CLI -------------------------------------------------------------------


def test_cli_endpoints_stdout_is_pure_json(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    app = write_fastapi_app(tmp_path)

    assert main([str(app), "--endpoints"]) == 0
    plain = capsys.readouterr()
    assert main([str(app), "--endpoints", "-v"]) == 0
    verbose = capsys.readouterr()

    assert json.loads(verbose.out) == json.loads(plain.out)
    assert "Mode: endpoints (verbose)" in verbose.err
    assert "Mode: endpoints (verbose)" not in verbose.out


def test_cli_endpoints_conflicts_with_journey(tmp_path: Path) -> None:
    app = write_fastapi_app(tmp_path)

    with pytest.raises(SystemExit) as excinfo:
        main([str(app), "--endpoints", "--journey"])

    assert excinfo.value.code == 2


def test_cli_endpoints_without_python_project_exits_one(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _write(tmp_path / "README.md", "# docs only\n")

    assert main([str(tmp_path), "--endpoints"]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert "No Python backend" in captured.err
