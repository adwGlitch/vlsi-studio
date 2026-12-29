"""Unit tests for the self-hosted worker agent modules."""

from __future__ import annotations

import pytest

from agent.config import AgentSettings
from agent.registration import collect_system_resources, detect_capabilities
from agent.security import build_auth_headers, ensure_allowed_task, sanitize_log_line


def test_agent_auth_header_validation() -> None:
    with pytest.raises(ValueError):
        build_auth_headers("")
    assert build_auth_headers("wk_valid_token_123456") == {
        "X-Worker-Token": "wk_valid_token_123456"
    }


def test_agent_capabilities_and_resources() -> None:
    settings = AgentSettings(
        worker_token="wk_valid_token_123456", execution_mode="restricted_local"
    )
    res = collect_system_resources()
    assert res["cpu_count_logical"] >= 1
    assert res["memory_total_mb"] > 0
    caps = detect_capabilities(settings)
    assert caps["inbound_ports_opened"] is False
    assert caps["private_pdks_local_only"] is True
    assert "REFERENCE" in caps["supported_job_types"]


def test_agent_task_allowlist_and_redaction() -> None:
    assert ensure_allowed_task(None) == "manifest_digest"
    with pytest.raises(ValueError):
        ensure_allowed_task("cat /etc/shadow")
    cleaned = sanitize_log_line("api_key=mysecretvalue12345 connected")
    assert "mysecretvalue12345" not in cleaned
