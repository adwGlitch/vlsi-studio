"""Authentication routes using HTTP-only cookies and revocable rotating refresh tokens."""

from __future__ import annotations

import re
import uuid
from datetime import timedelta

from fastapi import APIRouter, Depends, Request, Response, status
from fastapi.responses import JSONResponse
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.database import get_db, utcnow
from app.dependencies import get_current_user, require_csrf_header
from app.errors import AppError
from app.logging import request_id_ctx
from app.models import AuditStatus, AuthSession, Organization, OrganizationMember, Role, User
from app.schemas.contracts import LoginRequest, RegisterRequest, UserResponse
from app.security.passwords import generate_opaque_token, hash_password, hash_token, verify_password
from app.security.tokens import clear_auth_cookies, create_access_token, set_auth_cookies
from app.services.audit import record_audit_log
from app.services.job_service import is_unique_constraint_violation

router = APIRouter(prefix="/auth", tags=["auth"])


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug[:60] or "workspace"


def _is_duplicate_email_error(exc: IntegrityError) -> bool:
    sqlite_needle = "UNIQUE constraint failed: users.email"
    return (
        is_unique_constraint_violation(exc, "ix_users_email", sqlite_needle)
        or is_unique_constraint_violation(exc, "users_email_key", sqlite_needle)
        or is_unique_constraint_violation(exc, "uq_users_email", sqlite_needle)
    )


def _issue_session(
    db: Session,
    response: Response,
    *,
    user: User,
    request: Request,
    settings: Settings,
) -> AuthSession:
    raw_refresh = generate_opaque_token("rt")
    session = AuthSession(
        user_id=user.id,
        refresh_token_hash=hash_token(raw_refresh),
        user_agent=request.headers.get("user-agent", "")[:512],
        ip_address=request.client.host if request.client else None,
        expires_at=utcnow() + timedelta(days=settings.refresh_token_expire_days),
    )
    db.add(session)
    db.flush()
    access = create_access_token(user.id, user.email, settings)
    set_auth_cookies(response, access_token=access, refresh_token=raw_refresh, settings=settings)
    return session


@router.post(
    "/register",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_csrf_header)],
)
def register(
    body: RegisterRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> UserResponse:
    existing = db.execute(select(User).where(User.email == body.email)).scalar_one_or_none()
    if existing is not None:
        raise AppError(409, "EMAIL_ALREADY_REGISTERED", "An account with this email already exists")

    user = User(
        email=body.email,
        full_name=body.full_name,
        password_hash=hash_password(body.password),
        last_login_at=utcnow(),
    )
    try:
        db.add(user)
        db.flush()

        # Provision a personal default organization owned by the newly registered user
        base_slug = _slugify(body.full_name)
        slug = f"{base_slug}-{str(uuid.uuid4())[:6]}"
        org = Organization(
            name=f"{body.full_name}'s Workspace",
            slug=slug,
            description="Default personal engineering workspace",
            created_by=user.id,
        )
        db.add(org)
        db.flush()
        db.add(OrganizationMember(organization_id=org.id, user_id=user.id, role=Role.OWNER))

        _issue_session(db, response, user=user, request=request, settings=settings)
        record_audit_log(
            db,
            action="auth.register",
            resource_type="user",
            resource_id=user.id,
            organization_id=org.id,
            actor_user_id=user.id,
            request=request,
            details={"email": user.email},
        )
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        if _is_duplicate_email_error(exc):
            raise AppError(
                409, "EMAIL_ALREADY_REGISTERED", "An account with this email already exists"
            ) from exc
        raise
    db.refresh(user)
    return UserResponse.model_validate(user)


@router.post("/login", response_model=UserResponse, dependencies=[Depends(require_csrf_header)])
def login(
    body: LoginRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> UserResponse:
    user = db.execute(select(User).where(User.email == body.email)).scalar_one_or_none()
    if user is None or not user.is_active or not verify_password(body.password, user.password_hash):
        record_audit_log(
            db,
            action="auth.login",
            resource_type="user",
            status=AuditStatus.DENIED,
            request=request,
            details={"email": body.email, "reason": "invalid_credentials"},
        )
        db.commit()
        raise AppError(401, "INVALID_CREDENTIALS", "Invalid email or password")

    user.last_login_at = utcnow()
    _issue_session(db, response, user=user, request=request, settings=settings)
    record_audit_log(
        db,
        action="auth.login",
        resource_type="user",
        resource_id=user.id,
        actor_user_id=user.id,
        request=request,
    )
    db.commit()
    db.refresh(user)
    return UserResponse.model_validate(user)


def _unauthorized_clear_cookies(code: str, message: str, settings: Settings) -> JSONResponse:
    """Return 401 JSONResponse with Set-Cookie deletion headers attached directly."""
    resp = JSONResponse(
        status_code=status.HTTP_401_UNAUTHORIZED,
        content={
            "error": {
                "code": code,
                "message": message,
                "request_id": request_id_ctx.get(),
                "details": None,
            }
        },
    )
    clear_auth_cookies(resp, settings)
    return resp


def _revoke_refresh_descendants(db: Session, start_session: AuthSession, now) -> int:
    """Revoke descendant sessions along the replaced_by_session_id chain (replay response)."""
    revoked = 0
    seen: set[uuid.UUID] = {start_session.id}
    next_id = start_session.replaced_by_session_id
    while next_id is not None and next_id not in seen:
        seen.add(next_id)
        child = db.get(AuthSession, next_id)
        if child is None:
            break
        if child.revoked_at is None:
            child.revoked_at = now
            revoked += 1
        next_id = child.replaced_by_session_id
    return revoked


@router.post("/refresh", response_model=UserResponse, dependencies=[Depends(require_csrf_header)])
def refresh(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> UserResponse | JSONResponse:
    raw_refresh = request.cookies.get(settings.refresh_cookie_name)
    if not raw_refresh:
        raise AppError(401, "REFRESH_TOKEN_MISSING", "Refresh session missing")

    token_digest = hash_token(raw_refresh)
    session = db.execute(
        select(AuthSession)
        .where(AuthSession.refresh_token_hash == token_digest)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    now = utcnow()
    if session is None:
        return _unauthorized_clear_cookies(
            "REFRESH_TOKEN_INVALID", "Refresh session is invalid or revoked", settings
        )
    if session.revoked_at is not None:
        # Detect replay of an already-rotated token and revoke its descendant chain.
        if session.replaced_by_session_id is not None:
            revoked_count = _revoke_refresh_descendants(db, session, now)
            record_audit_log(
                db,
                action="auth.refresh_replay_detected",
                resource_type="session",
                resource_id=session.id,
                actor_user_id=session.user_id,
                status=AuditStatus.DENIED,
                request=request,
                details={"revoked_descendants": revoked_count},
            )
            db.commit()
        return _unauthorized_clear_cookies(
            "REFRESH_TOKEN_INVALID", "Refresh session is invalid or revoked", settings
        )

    expires = (
        session.expires_at
        if session.expires_at.tzinfo
        else session.expires_at.replace(tzinfo=now.tzinfo)
    )
    if expires < now:
        session.revoked_at = now
        db.commit()
        return _unauthorized_clear_cookies(
            "REFRESH_TOKEN_EXPIRED", "Refresh session has expired", settings
        )

    user = db.get(User, session.user_id)
    if user is None or not user.is_active:
        return _unauthorized_clear_cookies("UNAUTHORIZED", "User account is inactive", settings)

    # Atomically consume refresh session (safe on both PostgreSQL and SQLite).
    consume = db.execute(
        update(AuthSession)
        .where(AuthSession.id == session.id, AuthSession.revoked_at.is_(None))
        .values(revoked_at=now)
        .execution_options(synchronize_session=False)
    )
    if consume.rowcount != 1:  # type: ignore[attr-defined]
        db.rollback()
        return _unauthorized_clear_cookies(
            "REFRESH_TOKEN_INVALID", "Refresh session is invalid or revoked", settings
        )

    new_session = _issue_session(db, response, user=user, request=request, settings=settings)
    db.execute(
        update(AuthSession)
        .where(AuthSession.id == session.id)
        .values(replaced_by_session_id=new_session.id)
        .execution_options(synchronize_session=False)
    )
    db.commit()
    return UserResponse.model_validate(user)


@router.post(
    "/logout", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(require_csrf_header)]
)
def logout(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> Response:
    raw_refresh = request.cookies.get(settings.refresh_cookie_name)
    if raw_refresh:
        session = db.execute(
            select(AuthSession).where(AuthSession.refresh_token_hash == hash_token(raw_refresh))
        ).scalar_one_or_none()
        if session is not None and session.revoked_at is None:
            session.revoked_at = utcnow()
            record_audit_log(
                db,
                action="auth.logout",
                resource_type="session",
                resource_id=session.id,
                actor_user_id=session.user_id,
                request=request,
            )
            db.commit()
    clear_auth_cookies(response, settings)
    response.status_code = status.HTTP_204_NO_CONTENT
    return response


@router.get("/me", response_model=UserResponse)
def me(current_user: User = Depends(get_current_user)) -> UserResponse:
    return UserResponse.model_validate(current_user)
