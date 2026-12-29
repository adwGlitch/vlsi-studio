"""Audit logging helper ensuring sensitive data is never persisted."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import Request
from sqlalchemy.orm import Session

from app.logging import request_id_ctx
from app.models import AuditLog, AuditStatus

_BLOCKED_DETAIL_KEYS = frozenset(
    {"password", "password_hash", "token", "worker_token", "refresh_token", "secret", "api_key"}
)


def record_audit_log(
    db: Session,
    *,
    action: str,
    resource_type: str,
    resource_id: str | uuid.UUID | None = None,
    organization_id: uuid.UUID | None = None,
    actor_user_id: uuid.UUID | None = None,
    actor_worker_id: uuid.UUID | None = None,
    status: AuditStatus = AuditStatus.SUCCESS,
    request: Request | None = None,
    details: dict[str, Any] | None = None,
) -> AuditLog:
    sanitized_details = {
        k: ("[REDACTED]" if k.lower() in _BLOCKED_DETAIL_KEYS else v)
        for k, v in (details or {}).items()
    }
    ip_address = request.client.host if request and request.client else None
    user_agent = request.headers.get("user-agent", "")[:512] if request else None
    entry = AuditLog(
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        actor_worker_id=actor_worker_id,
        action=action,
        resource_type=resource_type,
        resource_id=str(resource_id) if resource_id is not None else None,
        status=status,
        ip_address=ip_address,
        user_agent=user_agent,
        request_id=request_id_ctx.get(),
        details_json=sanitized_details,
    )
    db.add(entry)
    return entry
