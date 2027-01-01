"""Design revision management endpoints enforcing immutable sealed snapshots."""

from __future__ import annotations

import hashlib
import json
import uuid

from fastapi import APIRouter, Depends, Query, Request, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import get_db, utcnow
from app.dependencies import get_current_user, require_csrf_header
from app.errors import AppError
from app.models import DesignRevision, Project, RevisionStatus, Role, SourceFile, User
from app.schemas.contracts import PaginatedResponse, RevisionCreateRequest, RevisionResponse
from app.security.rbac import require_project_role
from app.services.audit import record_audit_log

router = APIRouter(tags=["revisions"])

_MAX_REVISION_ALLOC_ATTEMPTS = 3


def _is_revision_number_conflict(exc: IntegrityError) -> bool:
    """Return True only for violations of uq_revision_project_number."""
    orig = exc.orig
    pgcode = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
    diag = getattr(orig, "diag", None)
    constraint = getattr(diag, "constraint_name", None)
    if pgcode is not None:
        return pgcode == "23505" and constraint == "uq_revision_project_number"
    text = str(orig)
    return (
        "UNIQUE constraint failed: design_revisions.project_id, design_revisions.revision_number"
        in text
    )


def _enrich_revision(db: Session, rev: DesignRevision) -> RevisionResponse:
    resp = RevisionResponse.model_validate(rev)
    resp.file_count = db.execute(
        select(func.count(SourceFile.id)).where(SourceFile.revision_id == rev.id)
    ).scalar_one()
    return resp


def _compute_manifest(db: Session, rev: DesignRevision) -> tuple[dict[str, object], str]:
    files = (
        db.execute(
            select(SourceFile)
            .where(SourceFile.revision_id == rev.id)
            .order_by(SourceFile.relative_path.asc())
        )
        .scalars()
        .all()
    )
    manifest_entries = [
        {
            "file_id": str(sf.id),
            "relative_path": sf.relative_path,
            "file_kind": sf.file_kind,
            "size_bytes": sf.size_bytes,
            "sha256_hash": sf.sha256_hash,
        }
        for sf in files
    ]
    manifest: dict[str, object] = {
        "schema_version": "0.1.0-m1",
        "project_id": str(rev.project_id),
        "revision_id": str(rev.id),
        "revision_number": rev.revision_number,
        "label": rev.label,
        "parent_revision_id": str(rev.parent_revision_id) if rev.parent_revision_id else None,
        "file_count": len(manifest_entries),
        "total_bytes": sum(sf.size_bytes for sf in files),
        "files": manifest_entries,
    }
    canonical = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return manifest, hashlib.sha256(canonical).hexdigest()


@router.post(
    "/projects/{project_id}/revisions",
    response_model=RevisionResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_csrf_header)],
)
def create_revision(
    project_id: uuid.UUID,
    body: RevisionCreateRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> RevisionResponse:
    actor_user_id = current_user.id
    # Non-locking pre-check so unauthorized callers cannot acquire FOR UPDATE
    # locks on another tenant's project row; re-verified under lock below.
    existing_project = db.get(Project, project_id)
    if existing_project is None:
        raise AppError(404, "PROJECT_NOT_FOUND", "Project not found")
    require_project_role(db, existing_project, actor_user_id, Role.ENGINEER)

    # End the read transaction opened by get_current_user before acquiring the
    # project lock so we start from a fresh snapshot (consistent with
    # upload_revision_file and seal_revision).
    db.rollback()

    last_conflict: IntegrityError | None = None
    for _attempt in range(_MAX_REVISION_ALLOC_ATTEMPTS):
        try:
            # Lock the parent project FOR UPDATE to serialize revision_number
            # allocation per project while preserving parent->child lock order
            # with upload_revision_file, seal_revision, and delete_project.
            project = db.execute(
                select(Project)
                .where(Project.id == project_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            ).scalar_one_or_none()
            if project is None:
                raise AppError(404, "PROJECT_NOT_FOUND", "Project not found")
            require_project_role(db, project, actor_user_id, Role.ENGINEER)

            if body.parent_revision_id is not None:
                parent = db.execute(
                    select(DesignRevision)
                    .where(DesignRevision.id == body.parent_revision_id)
                    .execution_options(populate_existing=True)
                ).scalar_one_or_none()
                if parent is None or parent.project_id != project.id:
                    raise AppError(
                        400,
                        "INVALID_PARENT_REVISION",
                        "Parent revision does not belong to project",
                    )

            max_num = db.execute(
                select(func.max(DesignRevision.revision_number)).where(
                    DesignRevision.project_id == project.id
                )
            ).scalar_one_or_none()
            rev = DesignRevision(
                project_id=project.id,
                revision_number=(max_num or 0) + 1,
                label=body.label.strip(),
                description=body.description,
                parent_revision_id=body.parent_revision_id,
                status=RevisionStatus.OPEN,
                created_by=actor_user_id,
            )
            db.add(rev)
            db.flush()

            if body.auto_seal:
                manifest, manifest_hash = _compute_manifest(db, rev)
                rev.manifest_json = manifest
                rev.manifest_hash = manifest_hash
                rev.status = RevisionStatus.SEALED
                rev.sealed_at = utcnow()

            record_audit_log(
                db,
                action="revision.create",
                resource_type="design_revision",
                resource_id=rev.id,
                organization_id=project.organization_id,
                actor_user_id=actor_user_id,
                request=request,
                details={"revision_number": rev.revision_number, "auto_seal": body.auto_seal},
            )
            db.commit()
        except AppError:
            db.rollback()
            raise
        except IntegrityError as exc:
            db.rollback()
            if not _is_revision_number_conflict(exc):
                raise
            last_conflict = exc
        else:
            # expire_on_commit=False keeps attributes populated from flush(), avoiding a
            # post-commit refresh race with concurrent delete_project on unsealed rows.
            return _enrich_revision(db, rev)

    raise AppError(
        409,
        "REVISION_NUMBER_CONFLICT",
        "Concurrent revision creation conflicted; please retry",
    ) from last_conflict


@router.get("/projects/{project_id}/revisions", response_model=PaginatedResponse[RevisionResponse])
def list_revisions(
    project_id: uuid.UUID,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> PaginatedResponse[RevisionResponse]:
    project = db.get(Project, project_id)
    if project is None:
        raise AppError(404, "PROJECT_NOT_FOUND", "Project not found")
    require_project_role(db, project, current_user.id, Role.VIEWER)

    base_q = select(DesignRevision).where(DesignRevision.project_id == project.id)
    total = db.execute(select(func.count()).select_from(base_q.subquery())).scalar_one()
    rows = (
        db.execute(
            base_q.order_by(DesignRevision.revision_number.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        .scalars()
        .all()
    )
    return PaginatedResponse(
        items=[_enrich_revision(db, r) for r in rows],
        total=total,
        page=page,
        page_size=page_size,
    )


@router.get("/revisions/{revision_id}", response_model=RevisionResponse)
def get_revision(
    revision_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> RevisionResponse:
    rev = db.get(DesignRevision, revision_id)
    if rev is None:
        raise AppError(404, "REVISION_NOT_FOUND", "Design revision not found")
    project = db.get(Project, rev.project_id)
    if project is None:
        raise AppError(404, "PROJECT_NOT_FOUND", "Project not found")
    require_project_role(db, project, current_user.id, Role.VIEWER)
    return _enrich_revision(db, rev)


@router.post(
    "/revisions/{revision_id}/seal",
    response_model=RevisionResponse,
    dependencies=[Depends(require_csrf_header)],
)
def seal_revision(
    revision_id: uuid.UUID,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> RevisionResponse:
    rev = db.get(DesignRevision, revision_id)
    if rev is None:
        raise AppError(404, "REVISION_NOT_FOUND", "Design revision not found")
    project = db.get(Project, rev.project_id)
    if project is None:
        raise AppError(404, "PROJECT_NOT_FOUND", "Project not found")
    require_project_role(db, project, current_user.id, Role.ENGINEER)

    rev_id = rev.id
    project_id = project.id
    actor_user_id = current_user.id
    db.rollback()

    # Lock parent project FOR SHARE then design_revisions FOR UPDATE (consistent
    # parent->child lock order with upload_revision_file and delete_project).
    locked_project = db.execute(
        select(Project)
        .where(Project.id == project_id)
        .with_for_update(read=True)
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if locked_project is None:
        db.rollback()
        raise AppError(404, "PROJECT_NOT_FOUND", "Project not found")
    try:
        require_project_role(db, locked_project, actor_user_id, Role.ENGINEER)
    except AppError:
        db.rollback()
        raise
    locked_rev = db.execute(
        select(DesignRevision)
        .where(DesignRevision.id == rev_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if locked_rev is None:
        db.rollback()
        raise AppError(404, "REVISION_NOT_FOUND", "Design revision not found")
    if locked_rev.project_id != locked_project.id:
        db.rollback()
        raise AppError(
            409,
            "REVISION_PROJECT_MISMATCH",
            "Design revision does not belong to this project",
        )
    if locked_rev.status == RevisionStatus.SEALED:
        db.rollback()
        raise AppError(
            409, "REVISION_ALREADY_SEALED", "Design revision is already sealed and immutable"
        )

    manifest, manifest_hash = _compute_manifest(db, locked_rev)
    locked_rev.manifest_json = manifest
    locked_rev.manifest_hash = manifest_hash
    locked_rev.status = RevisionStatus.SEALED
    locked_rev.sealed_at = utcnow()
    record_audit_log(
        db,
        action="revision.seal",
        resource_type="design_revision",
        resource_id=locked_rev.id,
        organization_id=locked_project.organization_id,
        actor_user_id=actor_user_id,
        request=request,
        details={"manifest_hash": manifest_hash, "file_count": manifest["file_count"]},
    )
    db.commit()
    db.refresh(locked_rev)
    return _enrich_revision(db, locked_rev)
