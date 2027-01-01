"""Project management CRUD endpoints with organization and project RBAC."""

from __future__ import annotations

import logging
import re
import uuid

from fastapi import APIRouter, Depends, Query, Request, Response, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies import get_current_user, require_csrf_header
from app.errors import AppError
from app.models import (
    Artifact,
    DesignRevision,
    EdaJob,
    OrganizationMember,
    PdkConfiguration,
    Project,
    ProjectMember,
    RevisionStatus,
    Role,
    SourceFile,
    User,
)
from app.schemas.contracts import (
    PaginatedResponse,
    ProjectCreateRequest,
    ProjectResponse,
    ProjectUpdateRequest,
)
from app.security.rbac import get_project_role, require_org_role, require_project_role
from app.services.audit import record_audit_log
from app.services.job_service import is_unique_constraint_violation
from app.services.storage import get_storage
from app.services.storage_cleanup import (
    CLEANUP_PENDING_ACTION,
    delete_storage_keys,
    record_cleanup_result,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/projects", tags=["projects"])


def _slugify(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    return slug[:100] or f"proj-{str(uuid.uuid4())[:6]}"


def _enrich_project(db: Session, project: Project, user_id: uuid.UUID) -> ProjectResponse:
    resp = ProjectResponse.model_validate(project)
    resp.my_role = get_project_role(db, project, user_id)
    resp.revision_count = db.execute(
        select(func.count(DesignRevision.id)).where(DesignRevision.project_id == project.id)
    ).scalar_one()
    resp.job_count = db.execute(
        select(func.count(EdaJob.id)).where(EdaJob.project_id == project.id)
    ).scalar_one()
    return resp


@router.post(
    "",
    response_model=ProjectResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_csrf_header)],
)
def create_project(
    body: ProjectCreateRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ProjectResponse:
    require_org_role(db, body.organization_id, current_user.id, Role.ENGINEER)

    if body.default_pdk_id is not None:
        pdk = db.get(PdkConfiguration, body.default_pdk_id)
        if pdk is None or (
            pdk.organization_id is not None and pdk.organization_id != body.organization_id
        ):
            raise AppError(
                400, "INVALID_PDK", "Selected PDK is not accessible to this organization"
            )

    base_slug = _slugify(body.name)
    slug = base_slug
    exists = db.execute(
        select(Project).where(
            Project.organization_id == body.organization_id,
            Project.slug == slug,
        )
    ).scalar_one_or_none()
    if exists is not None:
        slug = f"{base_slug[:90]}-{str(uuid.uuid4())[:6]}"

    project = Project(
        organization_id=body.organization_id,
        name=body.name.strip(),
        slug=slug,
        description=body.description,
        top_module=body.top_module,
        default_pdk_id=body.default_pdk_id,
        visibility=body.visibility,
        created_by=current_user.id,
    )
    try:
        db.add(project)
        db.flush()
        db.add(ProjectMember(project_id=project.id, user_id=current_user.id, role=Role.OWNER))
        record_audit_log(
            db,
            action="project.create",
            resource_type="project",
            resource_id=project.id,
            organization_id=project.organization_id,
            actor_user_id=current_user.id,
            request=request,
            details={"name": project.name, "visibility": project.visibility.value},
        )
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        if is_unique_constraint_violation(
            exc,
            "uq_project_org_slug",
            "UNIQUE constraint failed: projects.organization_id, projects.slug",
        ):
            raise AppError(
                409,
                "PROJECT_SLUG_EXISTS",
                "A project with this slug already exists in the organization",
            ) from exc
        raise
    return _enrich_project(db, project, current_user.id)


@router.get("", response_model=PaginatedResponse[ProjectResponse])
def list_projects(
    organization_id: uuid.UUID | None = Query(default=None),
    search: str | None = Query(default=None, max_length=120),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> PaginatedResponse[ProjectResponse]:
    org_ids = list(
        db.execute(
            select(OrganizationMember.organization_id).where(
                OrganizationMember.user_id == current_user.id
            )
        )
        .scalars()
        .all()
    )
    if organization_id is not None:
        require_org_role(db, organization_id, current_user.id, Role.VIEWER)
        org_ids = [organization_id]

    if not org_ids:
        return PaginatedResponse(items=[], total=0, page=page, page_size=page_size)

    query = select(Project).where(Project.organization_id.in_(org_ids))
    if search and search.strip():
        pattern = f"%{search.strip()}%"
        query = query.where(Project.name.ilike(pattern) | Project.slug.ilike(pattern))

    candidates = db.execute(query.order_by(Project.updated_at.desc())).scalars().all()
    # Filter strictly by effective project role (handles PRIVATE visibility)
    authorized = [p for p in candidates if get_project_role(db, p, current_user.id) is not None]
    total = len(authorized)
    slice_items = authorized[(page - 1) * page_size : page * page_size]
    return PaginatedResponse(
        items=[_enrich_project(db, p, current_user.id) for p in slice_items],
        total=total,
        page=page,
        page_size=page_size,
    )


@router.get("/{project_id}", response_model=ProjectResponse)
def get_project(
    project_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ProjectResponse:
    project = db.get(Project, project_id)
    if project is None:
        raise AppError(404, "PROJECT_NOT_FOUND", "Project not found")
    require_project_role(db, project, current_user.id, Role.VIEWER)
    return _enrich_project(db, project, current_user.id)


@router.patch(
    "/{project_id}",
    response_model=ProjectResponse,
    dependencies=[Depends(require_csrf_header)],
)
def update_project(
    project_id: uuid.UUID,
    body: ProjectUpdateRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> ProjectResponse:
    project = db.get(Project, project_id)
    if project is None:
        raise AppError(404, "PROJECT_NOT_FOUND", "Project not found")
    require_project_role(db, project, current_user.id, Role.ENGINEER)

    updates = body.model_dump(exclude_unset=True)
    if "default_pdk_id" in updates and updates["default_pdk_id"] is not None:
        pdk = db.get(PdkConfiguration, updates["default_pdk_id"])
        if pdk is None or (
            pdk.organization_id is not None and pdk.organization_id != project.organization_id
        ):
            raise AppError(
                400, "INVALID_PDK", "Selected PDK is not accessible to this organization"
            )

    for field, value in updates.items():
        setattr(project, field, value)

    record_audit_log(
        db,
        action="project.update",
        resource_type="project",
        resource_id=project.id,
        organization_id=project.organization_id,
        actor_user_id=current_user.id,
        request=request,
        details={"updated_fields": sorted(updates.keys())},
    )
    db.commit()
    db.refresh(project)
    return _enrich_project(db, project, current_user.id)


@router.delete(
    "/{project_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_csrf_header)],
)
def delete_project(
    project_id: uuid.UUID,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Response:
    actor_user_id = current_user.id
    # Non-locking pre-check prevents unauthorized callers from acquiring FOR UPDATE
    # locks on another tenant's project row; re-verified under lock below.
    existing_project = db.get(Project, project_id)
    if existing_project is None:
        raise AppError(404, "PROJECT_NOT_FOUND", "Project not found")
    require_project_role(db, existing_project, actor_user_id, Role.ADMIN)

    db.rollback()

    project = db.execute(
        select(Project)
        .where(Project.id == project_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if project is None:
        db.rollback()
        raise AppError(404, "PROJECT_NOT_FOUND", "Project not found")
    try:
        require_project_role(db, project, actor_user_id, Role.ADMIN)
    except AppError:
        db.rollback()
        raise

    # Return explicit 409 instead of PostgreSQL trigger/FK 500 on immutable revisions or job history
    sealed_count = db.execute(
        select(func.count(DesignRevision.id)).where(
            DesignRevision.project_id == project.id,
            DesignRevision.status == RevisionStatus.SEALED,
        )
    ).scalar_one()
    job_count = db.execute(
        select(func.count(EdaJob.id)).where(EdaJob.project_id == project.id)
    ).scalar_one()
    if sealed_count > 0 or job_count > 0:
        db.rollback()
        raise AppError(
            409,
            "PROJECT_HAS_IMMUTABLE_HISTORY",
            "Cannot delete a project containing sealed revisions or execution job history",
            details={"sealed_revisions": sealed_count, "jobs": job_count},
        )

    org_id = project.organization_id
    # Collect all referenced storage keys while holding Project FOR UPDATE
    source_keys = (
        db.execute(select(SourceFile.storage_key).where(SourceFile.project_id == project.id))
        .scalars()
        .all()
    )
    artifact_keys = (
        db.execute(select(Artifact.storage_key).where(Artifact.project_id == project.id))
        .scalars()
        .all()
    )
    expected_prefix = f"orgs/{org_id}/projects/{project.id}/"
    storage_keys = [
        k for k in dict.fromkeys([*source_keys, *artifact_keys]) if k.startswith(expected_prefix)
    ]
    cleanup_id = str(uuid.uuid4())

    record_audit_log(
        db,
        action="project.delete",
        resource_type="project",
        resource_id=project_id,
        organization_id=org_id,
        actor_user_id=actor_user_id,
        request=request,
        details={"storage_object_count": len(storage_keys), "cleanup_id": cleanup_id},
    )
    if storage_keys:
        record_audit_log(
            db,
            action=CLEANUP_PENDING_ACTION,
            resource_type="project",
            resource_id=project_id,
            organization_id=org_id,
            actor_user_id=actor_user_id,
            request=request,
            details={"cleanup_id": cleanup_id, "pending_keys": storage_keys},
        )

    db.delete(project)
    db.commit()

    # Delete storage blobs strictly AFTER DB commit; failures remain durable for replay
    if storage_keys:
        deleted_keys, failed_keys = delete_storage_keys(get_storage(), storage_keys)
        try:
            record_cleanup_result(
                db,
                project_id=project_id,
                organization_id=org_id,
                cleanup_id=cleanup_id,
                deleted_keys=deleted_keys,
                failed_keys=failed_keys,
                actor_user_id=actor_user_id,
            )
            db.commit()
        except Exception as exc:
            db.rollback()
            logger.warning(
                "Failed to persist project storage cleanup audit result "
                "project_id=%s cleanup_id=%s (%s)",
                project_id,
                cleanup_id,
                type(exc).__name__,
            )

    return Response(status_code=status.HTTP_204_NO_CONTENT)
