"""Shared pytest fixtures spinning up an isolated SQLite DB, local storage, and FastAPI client."""

from __future__ import annotations

import os
from collections.abc import Generator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

os.environ["VLSI_ENV"] = "test"
os.environ["VLSI_EVENT_BUS_BACKEND"] = "memory"
os.environ["VLSI_CELERY_TASK_ALWAYS_EAGER"] = "false"
os.environ["VLSI_STORAGE_BACKEND"] = "local"
os.environ["VLSI_COOKIE_SECURE"] = "false"
os.environ["VLSI_JWT_SECRET_KEY"] = "test-secret-key-at-least-32-bytes-long-for-pytest"

from app.config import get_settings
from app.database import Base, build_engine, reset_db_state
from app.main import create_app, seed_platform_pdks
from app.services.storage import LocalStorageBackend, set_storage_override

CSRF_HEADERS = {"X-Requested-With": "VLSI-Studio"}


@pytest.fixture()
def isolated_env(tmp_path: Path) -> Generator[dict[str, object], None, None]:
    db_file = tmp_path / "test_vlsi.sqlite3"
    storage_dir = tmp_path / "storage"
    os.environ["VLSI_DATABASE_URL"] = f"sqlite:///{db_file.as_posix()}"
    os.environ["VLSI_LOCAL_STORAGE_PATH"] = str(storage_dir)
    os.environ["VLSI_MAX_UPLOAD_BYTES"] = str(1024 * 1024)  # 1 MiB for fast oversize tests
    get_settings.cache_clear()

    engine = build_engine(f"sqlite:///{db_file.as_posix()}")
    Base.metadata.create_all(bind=engine)
    reset_db_state(engine)
    storage = LocalStorageBackend(storage_dir)
    set_storage_override(storage)
    seed_platform_pdks()

    app = create_app()
    yield {"app": app, "engine": engine, "storage": storage, "db_file": db_file}

    set_storage_override(None)
    reset_db_state(None)
    engine.dispose()
    get_settings.cache_clear()


@pytest.fixture()
def client(isolated_env: dict[str, object]) -> Generator[TestClient, None, None]:
    app = isolated_env["app"]
    with TestClient(app) as tc:  # type: ignore[arg-type]
        yield tc


def register_and_login(
    client: TestClient, email: str, full_name: str, password: str = "StrongPass#2026"
) -> dict[str, object]:
    res = client.post(
        "/api/v1/auth/register",
        json={"email": email, "full_name": full_name, "password": password},
        headers=CSRF_HEADERS,
    )
    assert res.status_code == 201, res.text
    return res.json()
