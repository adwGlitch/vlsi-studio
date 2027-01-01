"""Outbound job polling client (no public inbound ports required)."""

from __future__ import annotations

from typing import Any

import httpx

from agent.config import AgentSettings
from agent.security import build_auth_headers


def _job_headers(worker_token: str, fencing_token: str | None = None) -> dict[str, str]:
    headers = build_auth_headers(worker_token)
    if fencing_token:
        headers["X-Job-Fencing-Token"] = fencing_token
    return headers


def claim_job(client: httpx.Client, settings: AgentSettings) -> dict[str, Any] | None:
    resp = client.post(
        f"{settings.api_base}/workers/jobs/claim",
        headers=build_auth_headers(settings.worker_token),
    )
    if resp.status_code == 204:
        return None
    resp.raise_for_status()
    return resp.json()


def download_job_file(
    client: httpx.Client,
    settings: AgentSettings,
    job_id: str,
    file_id: str,
    fencing_token: str | None = None,
) -> bytes:
    resp = client.get(
        f"{settings.api_base}/workers/jobs/{job_id}/files/{file_id}",
        headers=_job_headers(settings.worker_token, fencing_token),
    )
    resp.raise_for_status()
    return resp.content


def post_job_event(
    client: httpx.Client,
    settings: AgentSettings,
    job_id: str,
    *,
    event_type: str = "LOG",
    level: str = "INFO",
    message: str,
    payload: dict[str, Any] | None = None,
    fencing_token: str | None = None,
) -> None:
    resp = client.post(
        f"{settings.api_base}/workers/jobs/{job_id}/events",
        json={
            "event_type": event_type,
            "level": level,
            "message": message,
            "payload_json": payload or {},
        },
        headers=_job_headers(settings.worker_token, fencing_token),
    )
    resp.raise_for_status()


def update_job_status(
    client: httpx.Client,
    settings: AgentSettings,
    job_id: str,
    *,
    status: str,
    result_json: dict[str, Any] | None = None,
    error_code: str | None = None,
    error_message: str | None = None,
    fencing_token: str | None = None,
) -> dict[str, Any]:
    resp = client.post(
        f"{settings.api_base}/workers/jobs/{job_id}/status",
        json={
            "status": status,
            "result_json": result_json,
            "error_code": error_code,
            "error_message": error_message,
        },
        headers=_job_headers(settings.worker_token, fencing_token),
    )
    resp.raise_for_status()
    return resp.json()
