"""Verified artifact upload helper back to the VLSI Studio control plane."""

from __future__ import annotations

from typing import Any

import httpx

from agent.config import AgentSettings
from agent.security import build_auth_headers


def upload_artifact(
    client: httpx.Client,
    settings: AgentSettings,
    job_id: str,
    *,
    filename: str,
    content: bytes,
    content_type: str = "application/json",
    artifact_type: str = "reference_report",
    fencing_token: str | None = None,
) -> dict[str, Any]:
    headers = build_auth_headers(settings.worker_token)
    if fencing_token:
        headers["X-Job-Fencing-Token"] = fencing_token
    resp = client.post(
        f"{settings.api_base}/workers/jobs/{job_id}/artifacts",
        files={"file": (filename, content, content_type)},
        data={"artifact_type": artifact_type},
        headers=headers,
    )
    resp.raise_for_status()
    return resp.json()
