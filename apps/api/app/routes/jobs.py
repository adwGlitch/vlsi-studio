"""Job submission, inspection, cancellation, events, and artifact retrieval endpoints."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Query, Request, Response, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.database import get_db
from app.dependencies import get_current_user, require_csrf_header
from app.errors import AppError
from app.models import (
    Artifact,
    DesignRevision,
    EdaJob,
    JobEvent,
    JobStatus,
    OrganizationMember,
    Project,
    Role,
    User,
)
from app.schemas.contracts import (
    ArtifactResponse,
    JobEventResponse,
    JobResponse,
    JobSubmitRequest,
    PaginatedResponse,
)
from app.security.rbac import get_project_role, require_project_role
from app.services.audit import record_audit_log
from app.services.celery_app import enqueue_reference_job
from app.services.job_service import (
    execute_reference_job_inline,
    is_cloud_dispatch_target,
    is_unique_constraint_violation,
    submit_job,
    transition_job_status,
)
from app.services.storage import get_storage

router = APIRouter(tags=["jobs"])


@router.post(
    "/jobs",
    response_model=JobResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_csrf_header)],
)
def create_job(
    body: JobSubmitRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    settings: Settings = Depends(get_settings),
) -> JobResponse:
    project = db.get(Project, body.project_id)
    if project is None:
        raise AppError(404, "PROJECT_NOT_FOUND", "Project not found")
    require_project_role(db, project, current_user.id, Role.ENGINEER)

    revision = db.get(DesignRevision, body.revision_id)
    if revision is None:
        raise AppError(404, "REVISION_NOT_FOUND", "Design revision not found")
    if revision.project_id != project.id:
        raise AppError(403, "FORBIDDEN", "Revision does not belong to the authorized project")

    project_id = project.id
    org_id = project.organization_id
    revision_id = revision.id
    user_id = current_user.id

    try:
        job, is_replay = submit_job(
            db,
            project=project,
            revision=revision,
            user_id=user_id,
            job_type=body.job_type,
            idempotency_key=body.idempotency_key,
            timeout_seconds=body.timeout_seconds,
            config_json=body.config_json,
            target_worker_type=body.target_worker_type,
        )
        if not is_replay:
            record_audit_log(
                db,
                action="job.submit",
                resource_type="eda_job",
                resource_id=job.id,
                organization_id=org_id,
                actor_user_id=user_id,
                request=request,
                details={"job_type": job.job_type.value, "revision_id": str(revision_id)},
            )
            db.commit()
            db.refresh(job)
    except IntegrityError as exc:
        db.rollback()
        if body.idempotency_key and is_unique_constraint_violation(
            exc,
            "uq_job_project_idempotency",
            "UNIQUE constraint failed: eda_jobs.project_id, eda_jobs.idempotency_key",
        ):
            existing = db.execute(
                select(EdaJob).where(
                    EdaJob.project_id == project_id,
                    EdaJob.idempotency_key == body.idempotency_key,
                )
            ).scalar_one_or_none()
            if existing is None:
                raise
            job = existing
            is_replay = True
        else:
            raise

    if is_replay:
        response.status_code = status.HTTP_200_OK
        response.headers["X-Idempotent-Replay"] = "true"
        return JobResponse.model_validate(job)

    if is_cloud_dispatch_target(body.target_worker_type):
        if settings.celery_task_always_eager:
            job = execute_reference_job_inline(db, job.id)
        else:
            enqueue_reference_job(job.id)
    db.refresh(job)
    return JobResponse.model_validate(job)


@router.get("/jobs", response_model=PaginatedResponse[JobResponse])
def list_jobs(
    project_id: uuid.UUID | None = Query(default=None),
    job_status: JobStatus | None = Query(default=None, alias="status"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> PaginatedResponse[JobResponse]:
    if project_id is not None:
        project = db.get(Project, project_id)
        if project is None:
            raise AppError(404, "PROJECT_NOT_FOUND", "Project not found")
        require_project_role(db, project, current_user.id, Role.VIEWER)
        allowed_project_ids = [project.id]
    else:
        org_ids = list(
            db.execute(
                select(OrganizationMember.organization_id).where(
                    OrganizationMember.user_id == current_user.id
                )
            )
            .scalars()
            .all()
        )
        if not org_ids:
            return PaginatedResponse(items=[], total=0, page=page, page_size=page_size)
        projects = (
            db.execute(select(Project).where(Project.organization_id.in_(org_ids))).scalars().all()
        )
        allowed_project_ids = [
            p.id for p in projects if get_project_role(db, p, current_user.id) is not None
        ]
        if not allowed_project_ids:
            return PaginatedResponse(items=[], total=0, page=page, page_size=page_size)

    base_q = select(EdaJob).where(EdaJob.project_id.in_(allowed_project_ids))
    if job_status is not None:
        base_q = base_q.where(EdaJob.status == job_status)

    total = db.execute(select(func.count()).select_from(base_q.subquery())).scalar_one()
    rows = (
        db.execute(
            base_q.order_by(EdaJob.created_at.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
        .scalars()
        .all()
    )
    return PaginatedResponse(
        items=[JobResponse.model_validate(r) for r in rows],
        total=total,
        page=page,
        page_size=page_size,
    )


def _get_authorized_job(
    db: Session, job_id: uuid.UUID, user_id: uuid.UUID, min_role: Role
) -> EdaJob:
    job = db.get(EdaJob, job_id)
    if job is None:
        raise AppError(404, "JOB_NOT_FOUND", "Job not found")
    project = db.get(Project, job.project_id)
    if project is None:
        raise AppError(404, "PROJECT_NOT_FOUND", "Project not found")
    require_project_role(db, project, user_id, min_role)
    return job


@router.get("/jobs/{job_id}", response_model=JobResponse)
def get_job(
    job_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> JobResponse:
    job = _get_authorized_job(db, job_id, current_user.id, Role.VIEWER)
    return JobResponse.model_validate(job)


@router.post(
    "/jobs/{job_id}/cancel",
    response_model=JobResponse,
    dependencies=[Depends(require_csrf_header)],
)
def cancel_job(
    job_id: uuid.UUID,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> JobResponse:
    _get_authorized_job(db, job_id, current_user.id, Role.ENGINEER)
    job = db.execute(
        select(EdaJob)
        .where(EdaJob.id == job_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if job is None:
        db.rollback()
        raise AppError(404, "JOB_NOT_FOUND", "Job not found")
    transition_job_status(db, job, target_status=JobStatus.CANCELLED)
    record_audit_log(
        db,
        action="job.cancel",
        resource_type="eda_job",
        resource_id=job.id,
        organization_id=job.organization_id,
        actor_user_id=current_user.id,
        request=request,
    )
    db.commit()
    db.refresh(job)
    return JobResponse.model_validate(job)


@router.get("/jobs/{job_id}/events", response_model=list[JobEventResponse])
def list_job_events(
    job_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[JobEventResponse]:
    job = _get_authorized_job(db, job_id, current_user.id, Role.VIEWER)
    rows = (
        db.execute(
            select(JobEvent)
            .where(JobEvent.job_id == job.id)
            .order_by(JobEvent.sequence_number.asc())
        )
        .scalars()
        .all()
    )
    return [JobEventResponse.model_validate(r) for r in rows]


@router.get("/jobs/{job_id}/artifacts", response_model=list[ArtifactResponse])
def list_job_artifacts(
    job_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[ArtifactResponse]:
    job = _get_authorized_job(db, job_id, current_user.id, Role.VIEWER)
    rows = (
        db.execute(
            select(Artifact).where(Artifact.job_id == job.id).order_by(Artifact.created_at.asc())
        )
        .scalars()
        .all()
    )
    return [ArtifactResponse.model_validate(r) for r in rows]


@router.get("/artifacts/{artifact_id}/download")
def download_artifact(
    artifact_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Response:
    artifact = db.get(Artifact, artifact_id)
    if artifact is None:
        raise AppError(404, "ARTIFACT_NOT_FOUND", "Artifact not found")
    project = db.get(Project, artifact.project_id)
    if project is None:
        raise AppError(404, "PROJECT_NOT_FOUND", "Project not found")
    require_project_role(db, project, current_user.id, Role.VIEWER)

    data = get_storage().get_bytes(artifact.storage_key)
    filename = artifact.name.replace('"', "")
    return Response(
        content=data,
        media_type=artifact.content_type or "application/octet-stream",
        headers={
            "X-Content-SHA256": artifact.sha256_hash,
            "Content-Disposition": f'attachment; filename="{filename}"',
        },
    )
