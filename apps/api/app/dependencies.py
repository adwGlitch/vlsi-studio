"""FastAPI dependencies for DB sessions, user auth, worker auth, and CSRF checks."""

from __future__ import annotations

import uuid

from fastapi import Depends, Header, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.database import get_db
from app.errors import AppError
from app.models import User, Worker
from app.security.passwords import hash_token
from app.security.tokens import decode_access_token


def get_current_user(
    request: Request,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> User:
    token = request.cookies.get(settings.access_cookie_name)
    if not token:
        raise AppError(401, "UNAUTHORIZED", "Authentication required")
    payload = decode_access_token(token, settings)
    if payload is None:
        raise AppError(401, "INVALID_TOKEN", "Invalid or expired session")
    try:
        user_id = uuid.UUID(str(payload["sub"]))
    except ValueError as exc:
        raise AppError(401, "INVALID_TOKEN", "Malformed session subject") from exc

    user = db.get(User, user_id)
    if user is None or not user.is_active:
        raise AppError(401, "UNAUTHORIZED", "User account is inactive or missing")
    return user


def get_optional_user(
    request: Request,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> User | None:
    token = request.cookies.get(settings.access_cookie_name)
    if not token:
        return None
    payload = decode_access_token(token, settings)
    if payload is None:
        return None
    try:
        user_id = uuid.UUID(str(payload["sub"]))
    except ValueError:
        return None
    user = db.get(User, user_id)
    return user if user is not None and user.is_active else None


def require_csrf_header(
    request: Request,
    settings: Settings = Depends(get_settings),
    x_requested_with: str | None = Header(default=None),
) -> None:
    """Defense-in-depth CSRF guard alongside SameSite HTTP-only cookies."""
    if not settings.enforce_csrf_header:
        return
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return
    # Worker-token endpoints are non-cookie authenticated and bypass browser CSRF checks
    if request.headers.get("X-Worker-Token"):
        return
    if x_requested_with != "VLSI-Studio":
        raise AppError(
            403,
            "CSRF_CHECK_FAILED",
            "Missing or invalid X-Requested-With header for state-changing request",
        )


def get_authenticated_worker(
    db: Session = Depends(get_db),
    x_worker_token: str | None = Header(default=None),
) -> Worker:
    if not x_worker_token:
        raise AppError(401, "WORKER_AUTH_REQUIRED", "Missing X-Worker-Token header")
    token_hash = hash_token(x_worker_token)
    worker = db.execute(
        select(Worker).where(Worker.api_key_hash == token_hash)
    ).scalar_one_or_none()
    if worker is None:
        raise AppError(401, "WORKER_AUTH_INVALID", "Invalid worker authentication token")
    return worker
