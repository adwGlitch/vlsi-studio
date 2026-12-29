"""Agent security utilities: auth headers, token validation, and local PDK boundary."""

from __future__ import annotations

from vlsi_worker_common.security import redact_sensitive_text, validate_reference_task


def build_auth_headers(worker_token: str) -> dict[str, str]:
    if not worker_token or len(worker_token.strip()) < 8:
        raise ValueError(
            "VLSI_AGENT_WORKER_TOKEN must be configured with a provisioned worker token"
        )
    return {"X-Worker-Token": worker_token.strip()}


def sanitize_log_line(line: str) -> str:
    return redact_sensitive_text(line)[:4000]


def ensure_allowed_task(task_name: str | None) -> str:
    return validate_reference_task(task_name)
