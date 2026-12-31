"""Authentication routes using HTTP-only cookies and revocable rotating refresh tokens."""

from __future__ import annotations

import re
import uuid
from datetime import timedelta

from fastapi import APIRouter, Depends, Request, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.database import get_db, utcnow
from app.dependencies import get_current_user, require_csrf_header
from app.errors import AppError
from app.models import AuditStatus, AuthSession, Organization, OrganizationMember, Role, User
from app.schemas.contracts import LoginRequest, RegisterRequest, UserResponse
from app.security.passwords import generate_opaque_token, hash_password, hash_token, verify_password
from app.security.tokens import clear_auth_cookies, create_access_token, set_auth_cookies
from app.services.audit import record_audit_log

router = APIRouter(prefix="/auth", tags=["auth"])


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug[:60] or "workspace"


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


@router.post("/refresh", response_model=UserResponse, dependencies=[Depends(require_csrf_header)])
def refresh(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> UserResponse:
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
    if session is None or session.revoked_at is not None:
        clear_auth_cookies(response, settings)
        raise AppError(401, "REFRESH_TOKEN_INVALID", "Refresh session is invalid or revoked")

    expires = (
        session.expires_at
        if session.expires_at.tzinfo
        else session.expires_at.replace(tzinfo=now.tzinfo)
    )
    if expires < now:
        session.revoked_at = now
        db.commit()
        clear_auth_cookies(response, settings)
        raise AppError(401, "REFRESH_TOKEN_EXPIRED", "Refresh session has expired")

    user = db.get(User, session.user_id)
    if user is None or not user.is_active:
        clear_auth_cookies(response, settings)
        raise AppError(401, "UNAUTHORIZED", "User account is inactive")

    # Rotate refresh token
    new_session = _issue_session(db, response, user=user, request=request, settings=settings)
    session.revoked_at = now
    session.replaced_by_session_id = new_session.id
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
