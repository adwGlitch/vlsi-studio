"""Worker fleet registration, heartbeat, outbound polling, and artifact upload routes."""

from __future__ import annotations

import uuid
from datetime import timedelta

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    Header,
    Query,
    Request,
    Response,
    UploadFile,
    status,
)
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.database import get_db, utcnow
from app.dependencies import (
    get_authenticated_worker,
    get_current_user,
    require_csrf_header,
)
from app.errors import AppError
from app.models import (
    DesignRevision,
    EdaJob,
    JobStatus,
    OrganizationMember,
    Role,
    SourceFile,
    User,
    Worker,
    WorkerStatus,
    WorkerType,
)
from app.schemas.contracts import (
    ArtifactResponse,
    JobEventResponse,
    JobResponse,
    WorkerClaimedJobPayload,
    WorkerHeartbeatRequest,
    WorkerJobEventCreateRequest,
    WorkerJobStatusUpdateRequest,
    WorkerProvisionRequest,
    WorkerProvisionResponse,
    WorkerRegisterRequest,
    WorkerResponse,
)
from app.security.passwords import generate_opaque_token, hash_token
from app.security.rbac import require_org_role
from app.services.audit import record_audit_log
from app.services.celery_app import enqueue_reference_job
from app.services.event_bus import emit_worker_ws_event
from app.services.job_service import (
    _lock_job,
    append_job_event,
    claim_next_job,
    compute_job_fencing_token,
    is_cloud_dispatch_target,
    recover_stale_jobs_and_workers,
    store_job_artifact,
    transition_job_status,
    verify_job_fencing_token,
)
from app.services.state_machine import TERMINAL_JOB_STATUSES
from app.services.storage import (
    build_artifact_storage_key,
    delete_object_offloop,
    get_storage,
    put_bytes_offloop,
    run_storage_call,
)

router = APIRouter(prefix="/workers", tags=["workers"])


@router.get("", response_model=list[WorkerResponse])
def list_workers(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[WorkerResponse]:
    org_ids = list(
        db.execute(
            select(OrganizationMember.organization_id).where(
                OrganizationMember.user_id == current_user.id
            )
        )
        .scalars()
        .all()
    )
    filters = [Worker.organization_id.is_(None)]
    if org_ids:
        filters.append(Worker.organization_id.in_(org_ids))
    rows = (
        db.execute(select(Worker).where(or_(*filters)).order_by(Worker.name.asc())).scalars().all()
    )
    return [WorkerResponse.model_validate(w) for w in rows]


@router.post(
    "/provision",
    response_model=WorkerProvisionResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_csrf_header)],
)
def provision_self_hosted_worker(
    body: WorkerProvisionRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> WorkerProvisionResponse:
    require_org_role(db, body.organization_id, current_user.id, Role.ADMIN)
    raw_token = generate_opaque_token("wk")
    worker = Worker(
        organization_id=body.organization_id,
        name=body.name.strip(),
        hostname=body.hostname.strip(),
        worker_type=WorkerType.SELF_HOSTED,
        status=WorkerStatus.OFFLINE,
        api_key_hash=hash_token(raw_token),
        supported_pdks_json=body.supported_pdks_json,
        labels_json=body.labels_json,
    )
    db.add(worker)
    db.flush()
    record_audit_log(
        db,
        action="worker.provision",
        resource_type="worker",
        resource_id=worker.id,
        organization_id=body.organization_id,
        actor_user_id=current_user.id,
        request=request,
        details={"name": worker.name, "worker_type": worker.worker_type.value},
    )
    db.commit()
    db.refresh(worker)
    return WorkerProvisionResponse(
        worker=WorkerResponse.model_validate(worker),
        worker_token=raw_token,
    )


@router.post("/register", response_model=WorkerResponse)
def register_worker(
    body: WorkerRegisterRequest,
    worker: Worker = Depends(get_authenticated_worker),
    db: Session = Depends(get_db),
) -> WorkerResponse:
    worker.name = body.name.strip()
    worker.hostname = body.hostname.strip()
    worker.version = body.version
    worker.capabilities_json = body.capabilities_json
    worker.resources_json = body.resources_json
    worker.supported_pdks_json = body.supported_pdks_json
    worker.labels_json = body.labels_json
    worker.status = WorkerStatus.ONLINE
    worker.last_heartbeat_at = utcnow()
    record_audit_log(
        db,
        action="worker.register",
        resource_type="worker",
        resource_id=worker.id,
        organization_id=worker.organization_id,
        actor_worker_id=worker.id,
        details={"hostname": worker.hostname, "version": worker.version},
    )
    db.commit()
    db.refresh(worker)
    emit_worker_ws_event(
        worker_id=str(worker.id),
        org_id=str(worker.organization_id) if worker.organization_id else None,
        event="WORKER_REGISTERED",
        status=worker.status.value,
        payload={"name": worker.name, "resources": worker.resources_json},
    )
    return WorkerResponse.model_validate(worker)


@router.post("/heartbeat", response_model=WorkerResponse)
def worker_heartbeat(
    body: WorkerHeartbeatRequest,
    worker: Worker = Depends(get_authenticated_worker),
    db: Session = Depends(get_db),
) -> WorkerResponse:
    worker_id = worker.id
    locked_worker = db.execute(
        select(Worker)
        .where(Worker.id == worker_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if locked_worker is None:
        db.rollback()
        raise AppError(401, "WORKER_AUTH_INVALID", "Invalid worker authentication token")

    now = utcnow()
    locked_worker.status = body.status
    locked_worker.resources_json = body.resources_json
    if body.capabilities_json is not None:
        locked_worker.capabilities_json = body.capabilities_json
    locked_worker.last_heartbeat_at = now
    # Flush Worker lock/mutation before touching EdaJob so lock order matches
    # recover_stale_jobs_and_workers (Worker -> EdaJob ORDER BY id ASC) and
    # prevents multi-row AB-BA deadlocks.
    db.flush()
    active_job_stmt = (
        select(EdaJob)
        .where(
            EdaJob.worker_id == locked_worker.id,
            EdaJob.status.in_((JobStatus.CLAIMED, JobStatus.RUNNING)),
        )
        .order_by(EdaJob.id.asc())
        .execution_options(populate_existing=True)
    )
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        active_job_stmt = active_job_stmt.with_for_update()
    active_jobs = db.execute(active_job_stmt).scalars().all()
    if active_jobs:
        new_lease_expiry = now + timedelta(seconds=get_settings().job_lease_seconds)
        for active_job in active_jobs:
            active_job.lease_expires_at = new_lease_expiry
            active_job.updated_at = now
    db.commit()
    db.refresh(locked_worker)
    emit_worker_ws_event(
        worker_id=str(locked_worker.id),
        org_id=str(locked_worker.organization_id) if locked_worker.organization_id else None,
        event="WORKER_HEARTBEAT",
        status=locked_worker.status.value,
        payload={"resources": locked_worker.resources_json},
    )
    return WorkerResponse.model_validate(locked_worker)


@router.post("/jobs/claim", response_model=WorkerClaimedJobPayload | None)
def worker_claim_job(
    worker: Worker = Depends(get_authenticated_worker),
    db: Session = Depends(get_db),
):
    job = claim_next_job(db, worker)
    if job is None:
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    revision = db.get(DesignRevision, job.revision_id)
    files = (
        db.execute(
            select(SourceFile)
            .where(SourceFile.revision_id == job.revision_id)
            .order_by(SourceFile.relative_path.asc())
        )
        .scalars()
        .all()
    )
    db.commit()
    db.refresh(job)
    fencing_token = compute_job_fencing_token(job, get_settings())
    return WorkerClaimedJobPayload(
        job=JobResponse.model_validate(job),
        fencing_token=fencing_token,
        manifest_hash=revision.manifest_hash if revision else None,
        manifest_json=revision.manifest_json if revision else {},
        files=[
            {
                "id": str(sf.id),
                "relative_path": sf.relative_path,
                "size_bytes": sf.size_bytes,
                "sha256_hash": sf.sha256_hash,
            }
            for sf in files
        ],
    )


def _assert_worker_owns_job(
    db: Session,
    worker_id: uuid.UUID,
    job_id: uuid.UUID,
    *,
    lock: bool = False,
    fencing_token: str | None = None,
    settings: Settings | None = None,
) -> EdaJob:
    job = _lock_job(db, job_id) if lock else db.get(EdaJob, job_id)
    if job is None:
        raise AppError(404, "JOB_NOT_FOUND", "Job not found")
    if job.worker_id != worker_id:
        raise AppError(403, "FORBIDDEN", "Worker is not assigned to this job")
    if not verify_job_fencing_token(job, fencing_token, settings or get_settings()):
        raise AppError(409, "STALE_JOB_LEASE", "Worker fencing token is missing or stale")
    return job


@router.get("/jobs/{job_id}/files/{file_id}")
def worker_download_job_file(
    job_id: uuid.UUID,
    file_id: uuid.UUID,
    worker: Worker = Depends(get_authenticated_worker),
    x_job_fencing_token: str | None = Header(default=None, alias="X-Job-Fencing-Token"),
    db: Session = Depends(get_db),
) -> Response:
    job = _assert_worker_owns_job(db, worker.id, job_id, fencing_token=x_job_fencing_token)
    if job.status in TERMINAL_JOB_STATUSES:
        raise AppError(409, "JOB_TERMINAL", "Cannot download files for a completed job")
    sf = db.get(SourceFile, file_id)
    if sf is None or sf.revision_id != job.revision_id:
        raise AppError(404, "FILE_NOT_FOUND", "File does not belong to this job's revision")
    data = get_storage().get_bytes(sf.storage_key)
    return Response(
        content=data,
        media_type=sf.content_type or "application/octet-stream",
        headers={"X-Content-SHA256": sf.sha256_hash},
    )


@router.post(
    "/jobs/{job_id}/events", response_model=JobEventResponse, status_code=status.HTTP_201_CREATED
)
def worker_post_event(
    job_id: uuid.UUID,
    body: WorkerJobEventCreateRequest,
    worker: Worker = Depends(get_authenticated_worker),
    x_job_fencing_token: str | None = Header(default=None, alias="X-Job-Fencing-Token"),
    db: Session = Depends(get_db),
) -> JobEventResponse:
    worker_id = worker.id
    job = _assert_worker_owns_job(
        db, worker_id, job_id, lock=True, fencing_token=x_job_fencing_token
    )
    if job.status in TERMINAL_JOB_STATUSES:
        raise AppError(409, "JOB_TERMINAL", "Cannot append events to a completed job")
    ev = append_job_event(
        db,
        job,
        event_type=body.event_type,
        level=body.level,
        message=body.message,
        payload=body.payload_json,
        worker_id=worker_id,
    )
    if job.status in (JobStatus.CLAIMED, JobStatus.RUNNING):
        job.lease_expires_at = utcnow() + timedelta(seconds=get_settings().job_lease_seconds)
    db.commit()
    db.refresh(ev)
    return JobEventResponse.model_validate(ev)


_WORKER_ALLOWED_TARGET_STATUSES = frozenset(
    {JobStatus.RUNNING, JobStatus.SUCCESS, JobStatus.FAILED}
)


@router.post("/jobs/{job_id}/status", response_model=JobResponse)
def worker_update_job_status(
    job_id: uuid.UUID,
    body: WorkerJobStatusUpdateRequest,
    worker: Worker = Depends(get_authenticated_worker),
    x_job_fencing_token: str | None = Header(default=None, alias="X-Job-Fencing-Token"),
    db: Session = Depends(get_db),
) -> JobResponse:
    if body.status not in _WORKER_ALLOWED_TARGET_STATUSES:
        raise AppError(
            403,
            "FORBIDDEN_WORKER_STATUS",
            f"Workers may only report RUNNING, SUCCESS, or FAILED (got {body.status.value})",
        )
    worker_id = worker.id
    job = _assert_worker_owns_job(
        db, worker_id, job_id, lock=True, fencing_token=x_job_fencing_token
    )
    if job.status in TERMINAL_JOB_STATUSES:
        raise AppError(409, "JOB_TERMINAL", "Cannot update status of a completed job")
    transition_job_status(
        db,
        job,
        target_status=body.status,
        worker_id=worker_id,
        result_json=body.result_json,
        error_code=body.error_code,
        error_message=body.error_message,
    )
    db.commit()
    db.refresh(job)
    return JobResponse.model_validate(job)


@router.post(
    "/jobs/{job_id}/artifacts",
    response_model=ArtifactResponse,
    status_code=status.HTTP_201_CREATED,
)
async def worker_upload_artifact(
    job_id: uuid.UUID,
    file: UploadFile = File(...),
    artifact_type: str = Form(default="reference_report"),
    worker: Worker = Depends(get_authenticated_worker),
    x_job_fencing_token: str | None = Header(default=None, alias="X-Job-Fencing-Token"),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> ArtifactResponse:
    worker_id = worker.id
    job = _assert_worker_owns_job(
        db, worker_id, job_id, fencing_token=x_job_fencing_token, settings=settings
    )
    if job.status in TERMINAL_JOB_STATUSES:
        raise AppError(409, "JOB_TERMINAL", "Cannot upload artifacts to a completed job")
    org_id = job.organization_id
    project_id = job.project_id
    # Close read snapshot before streaming bytes so concurrent cancellations/reassignments
    # are visible on SQLite and no idle-in-transaction lock stays open on PostgreSQL.
    db.rollback()

    chunks: list[bytes] = []
    total = 0
    while chunk := await file.read(65536):
        total += len(chunk)
        if total > settings.max_upload_bytes:
            raise AppError(413, "ARTIFACT_TOO_LARGE", "Artifact exceeds size limit")
        chunks.append(chunk)
    data = b"".join(chunks)
    chunks.clear()

    artifact_id = uuid.uuid4()
    storage_key = build_artifact_storage_key(org_id, project_id, job_id, artifact_id)
    content_type = (file.content_type or "application/json")[:128]
    storage = await run_storage_call(get_storage)
    stored = await put_bytes_offloop(storage, storage_key, data, content_type)

    committed = False
    try:
        job = _assert_worker_owns_job(
            db,
            worker_id,
            job_id,
            lock=True,
            fencing_token=x_job_fencing_token,
            settings=settings,
        )
        if job.status in TERMINAL_JOB_STATUSES:
            raise AppError(409, "JOB_TERMINAL", "Cannot upload artifacts to a completed job")

        artifact = store_job_artifact(
            db,
            job=job,
            name=file.filename or "artifact.json",
            data=data,
            content_type=content_type,
            artifact_type=artifact_type[:64],
            artifact_id=artifact_id,
            stored=stored,
        )
        db.commit()
        committed = True
    except BaseException:
        try:
            db.rollback()
        finally:
            if not committed:
                await delete_object_offloop(storage, stored.key)
        raise
    db.refresh(artifact)
    return ArtifactResponse.model_validate(artifact)


@router.post("/recover", dependencies=[Depends(require_csrf_header)])
def trigger_recovery(
    request: Request,
    organization_id: uuid.UUID | None = Query(default=None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> dict[str, int]:
    admin_org_ids = sorted(
        set(
            db.execute(
                select(OrganizationMember.organization_id).where(
                    OrganizationMember.user_id == current_user.id,
                    OrganizationMember.role.in_((Role.OWNER, Role.ADMIN)),
                )
            )
            .scalars()
            .all()
        )
    )
    if not admin_org_ids:
        raise AppError(403, "FORBIDDEN", "Admin permission required to trigger recovery")
    if organization_id is not None:
        if organization_id not in admin_org_ids:
            raise AppError(
                403,
                "FORBIDDEN",
                "Admin permission required for the requested organization",
            )
        scoped_org_ids = [organization_id]
    else:
        scoped_org_ids = admin_org_ids

    requeued_ids: list[uuid.UUID] = []
    summary = recover_stale_jobs_and_workers(
        db,
        organization_ids=scoped_org_ids,
        include_global_workers=False,
        requeued_job_ids=requeued_ids,
    )
    for oid in scoped_org_ids:
        record_audit_log(
            db,
            action="worker.recover",
            resource_type="worker_recovery",
            organization_id=oid,
            actor_user_id=current_user.id,
            request=request,
            details={"organization_ids": [str(o) for o in scoped_org_ids], **summary},
        )
    db.commit()
    if requeued_ids:
        rows = db.execute(
            select(EdaJob.id, EdaJob.status, EdaJob.payload_json).where(EdaJob.id.in_(requeued_ids))
        ).all()
        row_by_id = {row.id: row for row in rows}
        for jid in requeued_ids:
            row = row_by_id.get(jid)
            if row is None or row.status != JobStatus.QUEUED:
                continue
            desired_type = (
                row.payload_json.get("target_worker_type")
                if isinstance(row.payload_json, dict)
                else None
            )
            if is_cloud_dispatch_target(desired_type):
                enqueue_reference_job(jid)
    return summary
