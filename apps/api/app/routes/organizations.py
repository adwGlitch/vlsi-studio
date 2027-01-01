"""Organization management, membership, and audit log endpoints."""

from __future__ import annotations

import re
import uuid

from fastapi import APIRouter, Depends, Query, Request, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies import get_current_user, require_csrf_header
from app.errors import AppError
from app.models import AuditLog, Organization, OrganizationMember, Role, User
from app.schemas.contracts import (
    AuditLogResponse,
    OrganizationCreateRequest,
    OrganizationMemberCreateRequest,
    OrganizationMemberResponse,
    OrganizationResponse,
    PaginatedResponse,
)
from app.security.rbac import require_org_role
from app.services.audit import record_audit_log
from app.services.job_service import is_unique_constraint_violation

router = APIRouter(prefix="/organizations", tags=["organizations"])


def _slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return slug[:100] or f"org-{str(uuid.uuid4())[:6]}"


def _is_org_slug_conflict(exc: IntegrityError) -> bool:
    sqlite_needle = "UNIQUE constraint failed: organizations.slug"
    return (
        is_unique_constraint_violation(exc, "ix_organizations_slug", sqlite_needle)
        or is_unique_constraint_violation(exc, "organizations_slug_key", sqlite_needle)
        or is_unique_constraint_violation(exc, "uq_organizations_slug", sqlite_needle)
    )


@router.post(
    "",
    response_model=OrganizationResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_csrf_header)],
)
def create_organization(
    body: OrganizationCreateRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> OrganizationResponse:
    actor_user_id = current_user.id
    base_slug = body.slug or _slugify(body.name)
    slug = base_slug
    exists = db.execute(select(Organization).where(Organization.slug == slug)).scalar_one_or_none()
    if exists is not None:
        if body.slug is not None:
            raise AppError(409, "ORG_SLUG_TAKEN", f"Organization slug '{slug}' is already in use")
        slug = f"{base_slug[:90]}-{str(uuid.uuid4())[:6]}"

    max_attempts = 1 if body.slug is not None else 3
    last_conflict: IntegrityError | None = None
    for attempt in range(max_attempts):
        if attempt > 0:
            slug = f"{base_slug[:90]}-{str(uuid.uuid4())[:6]}"
        org = Organization(
            name=body.name.strip(),
            slug=slug,
            description=body.description,
            created_by=actor_user_id,
        )
        try:
            db.add(org)
            db.flush()
            db.add(
                OrganizationMember(organization_id=org.id, user_id=actor_user_id, role=Role.OWNER)
            )
            record_audit_log(
                db,
                action="organization.create",
                resource_type="organization",
                resource_id=org.id,
                organization_id=org.id,
                actor_user_id=actor_user_id,
                request=request,
                details={"slug": slug},
            )
            db.commit()
        except IntegrityError as exc:
            db.rollback()
            if not _is_org_slug_conflict(exc):
                raise
            last_conflict = exc
            if body.slug is not None:
                raise AppError(
                    409, "ORG_SLUG_TAKEN", f"Organization slug '{slug}' is already in use"
                ) from exc
        else:
            db.refresh(org)
            resp = OrganizationResponse.model_validate(org)
            resp.my_role = Role.OWNER
            return resp

    raise AppError(
        409, "ORG_SLUG_TAKEN", f"Organization slug '{slug}' is already in use"
    ) from last_conflict


@router.get("", response_model=PaginatedResponse[OrganizationResponse])
def list_organizations(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> PaginatedResponse[OrganizationResponse]:
    base_q = (
        select(Organization, OrganizationMember.role)
        .join(OrganizationMember, OrganizationMember.organization_id == Organization.id)
        .where(OrganizationMember.user_id == current_user.id)
    )
    total = db.execute(select(func.count()).select_from(base_q.subquery())).scalar_one()
    rows = db.execute(
        base_q.order_by(Organization.created_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).all()
    items = []
    for org, role in rows:
        item = OrganizationResponse.model_validate(org)
        item.my_role = role
        items.append(item)
    return PaginatedResponse(items=items, total=total, page=page, page_size=page_size)


@router.get("/{organization_id}", response_model=OrganizationResponse)
def get_organization(
    organization_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> OrganizationResponse:
    role = require_org_role(db, organization_id, current_user.id, Role.VIEWER)
    org = db.get(Organization, organization_id)
    if org is None:
        raise AppError(404, "ORGANIZATION_NOT_FOUND", "Organization not found")
    resp = OrganizationResponse.model_validate(org)
    resp.my_role = role
    return resp


@router.get("/{organization_id}/members", response_model=list[OrganizationMemberResponse])
def list_organization_members(
    organization_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[OrganizationMemberResponse]:
    require_org_role(db, organization_id, current_user.id, Role.VIEWER)
    rows = db.execute(
        select(OrganizationMember, User)
        .join(User, User.id == OrganizationMember.user_id)
        .where(OrganizationMember.organization_id == organization_id)
        .order_by(OrganizationMember.created_at.asc())
    ).all()
    return [
        OrganizationMemberResponse(
            id=member.id,
            organization_id=member.organization_id,
            user_id=member.user_id,
            email=user.email,
            full_name=user.full_name,
            role=member.role,
            created_at=member.created_at,
        )
        for member, user in rows
    ]


@router.post(
    "/{organization_id}/members",
    response_model=OrganizationMemberResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_csrf_header)],
)
def add_organization_member(
    organization_id: uuid.UUID,
    body: OrganizationMemberCreateRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> OrganizationMemberResponse:
    caller_role = require_org_role(db, organization_id, current_user.id, Role.ADMIN)
    if body.role == Role.OWNER and caller_role != Role.OWNER:
        raise AppError(403, "FORBIDDEN", "Only an organization OWNER can assign the OWNER role")

    target_user = db.execute(select(User).where(User.email == body.email)).scalar_one_or_none()
    if target_user is None:
        raise AppError(404, "USER_NOT_FOUND", "No registered user matches that email address")

    existing = db.execute(
        select(OrganizationMember).where(
            OrganizationMember.organization_id == organization_id,
            OrganizationMember.user_id == target_user.id,
        )
    ).scalar_one_or_none()
    if existing is not None:
        raise AppError(
            409, "MEMBER_ALREADY_EXISTS", "User is already a member of this organization"
        )

    member = OrganizationMember(
        organization_id=organization_id,
        user_id=target_user.id,
        role=body.role,
    )
    try:
        db.add(member)
        record_audit_log(
            db,
            action="organization.member_add",
            resource_type="organization_member",
            resource_id=target_user.id,
            organization_id=organization_id,
            actor_user_id=current_user.id,
            request=request,
            details={"email": target_user.email, "role": body.role.value},
        )
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        if is_unique_constraint_violation(
            exc,
            "uq_org_member_org_user",
            (
                "UNIQUE constraint failed: "
                "organization_members.organization_id, organization_members.user_id"
            ),
        ):
            raise AppError(
                409, "MEMBER_ALREADY_EXISTS", "User is already a member of this organization"
            ) from exc
        raise
    db.refresh(member)
    return OrganizationMemberResponse(
        id=member.id,
        organization_id=member.organization_id,
        user_id=member.user_id,
        email=target_user.email,
        full_name=target_user.full_name,
        role=member.role,
        created_at=member.created_at,
    )


@router.get("/{organization_id}/audit-logs", response_model=PaginatedResponse[AuditLogResponse])
def list_organization_audit_logs(
    organization_id: uuid.UUID,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> PaginatedResponse[AuditLogResponse]:
    require_org_role(db, organization_id, current_user.id, Role.ADMIN)
    base_q = select(AuditLog).where(AuditLog.organization_id == organization_id)
    total = db.execute(select(func.count()).select_from(base_q.subquery())).scalar_one()
    rows = (
        db.execute(
            base_q.order_by(AuditLog.created_at.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        .scalars()
        .all()
    )
    return PaginatedResponse(
        items=[AuditLogResponse.model_validate(r) for r in rows],
        total=total,
        page=page,
        page_size=page_size,
    )
