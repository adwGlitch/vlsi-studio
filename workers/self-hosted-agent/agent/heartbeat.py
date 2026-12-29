"""Outbound worker heartbeat reporting health and resource availability."""

from __future__ import annotations

from typing import Any

import httpx

from agent.config import AgentSettings
from agent.registration import collect_system_resources, detect_capabilities
from agent.security import build_auth_headers


def send_heartbeat(
    client: httpx.Client,
    settings: AgentSettings,
    *,
    status: str = "ONLINE",
    include_capabilities: bool = False,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "status": status,
        "resources_json": collect_system_resources(),
    }
    if include_capabilities:
        payload["capabilities_json"] = detect_capabilities(settings)
    resp = client.post(
        f"{settings.api_base}/workers/heartbeat",
        json=payload,
        headers=build_auth_headers(settings.worker_token),
    )
    resp.raise_for_status()
    return resp.json()
