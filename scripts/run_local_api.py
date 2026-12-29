"""Run VLSI Studio API locally in standalone dev mode (SQLite + local storage + memory event bus)."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import uvicorn

ROOT = Path(__file__).resolve().parents[1]
for rel in (
    "apps/api",
    "workers/common",
    "workers/reference-worker",
    "engines/common",
    "core/vlsi-ir",
):
    sys.path.insert(0, str(ROOT / rel))

os.environ.setdefault("VLSI_ENV", "development")
os.environ.setdefault("VLSI_DATABASE_URL", f"sqlite:///{(ROOT / 'dev_vlsi.sqlite3').as_posix()}")
os.environ.setdefault("VLSI_STORAGE_BACKEND", "local")
os.environ.setdefault("VLSI_LOCAL_STORAGE_PATH", str(ROOT / ".local-storage"))
os.environ.setdefault("VLSI_EVENT_BUS_BACKEND", "memory")
os.environ.setdefault("VLSI_CELERY_TASK_ALWAYS_EAGER", "true")
os.environ.setdefault("VLSI_COOKIE_SECURE", "false")

from app.database import Base, get_engine  # noqa: E402
from app.main import app, seed_platform_pdks  # noqa: E402

if __name__ == "__main__":
    Base.metadata.create_all(bind=get_engine())
    seed_platform_pdks()
    uvicorn.run(app, host="127.0.0.1", port=8000)
