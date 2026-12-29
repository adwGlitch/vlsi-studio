"""Role-based access control (RBAC) enforcement helpers."""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.errors import AppError
from app.models import (
    OrganizationMember,
    Project,
    ProjectMember,
    ProjectVisibility,
    Role,
)

ROLE_RANK: dict[Role, int] = {
    Role.VIEWER: 1,
    Role.ENGINEER: 2,
    Role.ADMIN: 3,
    Role.OWNER: 4,
}


def has_min_role(actual: Role | None, required: Role) -> bool:
    if actual is None:
        return False
    return ROLE_RANK[actual] >= ROLE_RANK[required]


def get_org_role(db: Session, organization_id: uuid.UUID, user_id: uuid.UUID) -> Role | None:
    stmt = select(OrganizationMember.role).where(
        OrganizationMember.organization_id == organization_id,
        OrganizationMember.user_id == user_id,
    )
    return db.execute(stmt).scalar_one_or_none()


def require_org_role(
    db: Session, organization_id: uuid.UUID, user_id: uuid.UUID, min_role: Role
) -> Role:
    role = get_org_role(db, organization_id, user_id)
    if not has_min_role(role, min_role):
        raise AppError(403, "FORBIDDEN", "Insufficient organization permissions")
    assert role is not None
    return role


def get_project_role(db: Session, project: Project, user_id: uuid.UUID) -> Role | None:
    org_role = get_org_role(db, project.organization_id, user_id)
    proj_role = db.execute(
        select(ProjectMember.role).where(
            ProjectMember.project_id == project.id,
            ProjectMember.user_id == user_id,
        )
    ).scalar_one_or_none()

    if project.visibility == ProjectVisibility.PRIVATE:
        # Org OWNER/ADMIN retain governance access; explicit project member or creator has access
        if proj_role is not None:
            if org_role is not None and org_role in (Role.OWNER, Role.ADMIN):
                return org_role if ROLE_RANK[org_role] > ROLE_RANK[proj_role] else proj_role
            return proj_role
        if org_role in (Role.OWNER, Role.ADMIN):
            return org_role
        return None

    # ORGANIZATION visibility: highest of org_role and explicit project_role
    if org_role is not None and proj_role is not None:
        return org_role if ROLE_RANK[org_role] >= ROLE_RANK[proj_role] else proj_role
    return proj_role or org_role


def require_project_role(db: Session, project: Project, user_id: uuid.UUID, min_role: Role) -> Role:
    role = get_project_role(db, project, user_id)
    if not has_min_role(role, min_role):
        raise AppError(403, "FORBIDDEN", "Insufficient project permissions")
    assert role is not None
    return role
