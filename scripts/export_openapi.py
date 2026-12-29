"""Export the live FastAPI OpenAPI schema to docs/api/openapi.json."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for rel in (
    "apps/api",
    "workers/common",
    "workers/reference-worker",
    "engines/common",
    "core/vlsi-ir",
):
    sys.path.insert(0, str(ROOT / rel))

from app.main import create_app  # noqa: E402


def main() -> None:
    app = create_app()
    out = ROOT / "docs" / "api" / "openapi.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(app.openapi(), indent=2), encoding="utf-8")
    print(f"Wrote OpenAPI spec to {out}")


if __name__ == "__main__":
    main()
