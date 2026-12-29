"""Domain service for EDA job orchestration, events, recovery, and artifacts."""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import utcnow
from app.errors import AppError
from app.models import (
    Artifact,
    DesignRevision,
    EdaJob,
    JobEvent,
    JobEventType,
    JobStatus,
    JobType,
    LogLevel,
    Project,
    RevisionStatus,
    SourceFile,
    Worker,
    WorkerStatus,
    WorkerType,
)
from app.services.event_bus import emit_job_ws_event
from app.services.state_machine import TERMINAL_JOB_STATUSES, validate_job_transition
from app.services.storage import (
    build_artifact_storage_key,
    get_storage,
)
from vlsi_worker_common.security import redact_sensitive_text, validate_reference_task


def _next_sequence_number(db: Session, job_id: uuid.UUID) -> int:
    current_max = db.execute(
        select(func.max(JobEvent.sequence_number)).where(JobEvent.job_id == job_id)
    ).scalar_one_or_none()
    return (current_max or 0) + 1


def append_job_event(
    db: Session,
    job: EdaJob,
    *,
    event_type: JobEventType,
    message: str,
    level: LogLevel = LogLevel.INFO,
    payload: dict[str, Any] | None = None,
    worker_id: uuid.UUID | None = None,
) -> JobEvent:
    sanitized_message = redact_sensitive_text(message)
    event = JobEvent(
        job_id=job.id,
        sequence_number=_next_sequence_number(db, job.id),
        event_type=event_type,
        level=level,
        message=sanitized_message,
        payload_json=payload or {},
        worker_id=worker_id,
    )
    db.add(event)
    db.flush()
    emit_job_ws_event(
        job_id=str(job.id),
        org_id=str(job.organization_id),
        event=event_type.value,
        status=job.status.value,
        sequence_number=event.sequence_number,
        level=level.value,
        message=sanitized_message,
        payload=payload or {},
    )
    return event


def submit_job(
    db: Session,
    *,
    project: Project,
    revision: DesignRevision,
    user_id: uuid.UUID,
    job_type: JobType,
    idempotency_key: str | None = None,
    timeout_seconds: int = 300,
    config_json: dict[str, Any] | None = None,
    target_worker_type: WorkerType | None = None,
) -> tuple[EdaJob, bool]:
    """Create and queue a job. Returns (job, is_idempotent_replay)."""
    if revision.project_id != project.id:
        raise AppError(400, "REVISION_PROJECT_MISMATCH", "Revision does not belong to this project")

    if revision.status != RevisionStatus.SEALED:
        raise AppError(
            409,
            "REVISION_NOT_SEALED",
            "Design revision must be sealed before submitting an execution job",
        )

    if job_type != JobType.REFERENCE:
        raise AppError(
            501,
            "JOB_TYPE_PLANNED",
            (
                f"Job type '{job_type.value}' is registered as a planned capability "
                "and is not executed in M1."
            ),
            details={"supported_job_types": [JobType.REFERENCE.value]},
        )

    cfg = dict(config_json or {})
    # Never accept arbitrary shell commands
    forbidden_keys = {"command", "cmd", "shell", "script", "exec", "args"}
    found_forbidden = sorted(k for k in cfg if k.lower() in forbidden_keys)
    if found_forbidden:
        raise AppError(
            400,
            "FORBIDDEN_JOB_PARAMETER",
            f"Arbitrary command execution parameters are disallowed: {found_forbidden}",
        )

    try:
        validated_task = validate_reference_task(
            str(cfg["task_name"]) if "task_name" in cfg else "manifest_digest"
        )
    except ValueError as exc:
        raise AppError(400, "INVALID_REFERENCE_TASK", str(exc)) from exc
    cfg["task_name"] = validated_task

    if idempotency_key:
        existing = db.execute(
            select(EdaJob).where(
                EdaJob.project_id == project.id,
                EdaJob.idempotency_key == idempotency_key,
            )
        ).scalar_one_or_none()
        if existing is not None:
            return existing, True

    settings = get_settings()
    job = EdaJob(
        organization_id=project.organization_id,
        project_id=project.id,
        revision_id=revision.id,
        submitted_by=user_id,
        job_type=job_type,
        status=JobStatus.QUEUED,
        idempotency_key=idempotency_key,
        payload_json={
            "revision_label": revision.label,
            "manifest_hash": revision.manifest_hash,
            "target_worker_type": target_worker_type.value if target_worker_type else None,
        },
        config_json=cfg,
        max_retries=settings.job_max_retries,
        timeout_seconds=timeout_seconds,
        queued_at=utcnow(),
    )
    db.add(job)
    db.flush()

    append_job_event(
        db,
        job,
        event_type=JobEventType.QUEUED,
        message=f"Job queued for revision '{revision.label}' (task={validated_task})",
        payload={"task_name": validated_task, "manifest_hash": revision.manifest_hash},
    )
    return job, False


def claim_next_job(db: Session, worker: Worker) -> EdaJob | None:
    """Atomically claim the oldest eligible QUEUED job for a worker."""
    settings = get_settings()
    now = utcnow()
    query = (
        select(EdaJob)
        .join(Project, Project.id == EdaJob.project_id)
        .where(EdaJob.status == JobStatus.QUEUED)
        .order_by(EdaJob.queued_at.asc())
    )
    # Self-hosted workers may only claim jobs from their own organization.
    if worker.worker_type == WorkerType.SELF_HOSTED:
        if worker.organization_id is None:
            return None
        query = query.where(EdaJob.organization_id == worker.organization_id)

    if db.bind is not None and db.bind.dialect.name == "postgresql":
        query = query.with_for_update(skip_locked=True)
    candidates = db.execute(query.limit(20)).scalars().all()
    for job in candidates:
        desired_type = job.payload_json.get("target_worker_type")
        if desired_type and desired_type != worker.worker_type.value:
            continue
        validate_job_transition(job.status, JobStatus.CLAIMED)
        job.status = JobStatus.CLAIMED
        job.worker_id = worker.id
        job.claimed_at = now
        job.lease_expires_at = now + timedelta(seconds=settings.job_lease_seconds)
        append_job_event(
            db,
            job,
            event_type=JobEventType.CLAIMED,
            message=f"Claimed by worker '{worker.name}' ({worker.worker_type.value})",
            worker_id=worker.id,
            payload={"worker_name": worker.name, "worker_type": worker.worker_type.value},
        )
        return job
    return None


def transition_job_status(
    db: Session,
    job: EdaJob,
    *,
    target_status: JobStatus,
    worker_id: uuid.UUID | None = None,
    result_json: dict[str, Any] | None = None,
    error_code: str | None = None,
    error_message: str | None = None,
) -> EdaJob:
    validate_job_transition(job.status, target_status)
    now = utcnow()
    job.status = target_status
    if target_status == JobStatus.RUNNING:
        job.started_at = job.started_at or now
        job.lease_expires_at = now + timedelta(seconds=get_settings().job_lease_seconds)
        append_job_event(
            db,
            job,
            event_type=JobEventType.STARTED,
            message="Job execution started",
            worker_id=worker_id or job.worker_id,
        )
    elif target_status == JobStatus.SUCCESS:
        job.finished_at = now
        job.lease_expires_at = None
        job.result_json = result_json or {}
        append_job_event(
            db,
            job,
            event_type=JobEventType.COMPLETED,
            message="Job completed successfully",
            worker_id=worker_id or job.worker_id,
            payload=result_json or {},
        )
    elif target_status == JobStatus.FAILED:
        job.finished_at = now
        job.lease_expires_at = None
        job.error_code = error_code or "EXECUTION_FAILED"
        sanitized_err = redact_sensitive_text(error_message or "Job failed")
        job.error_message = sanitized_err
        if result_json is not None:
            job.result_json = result_json
        append_job_event(
            db,
            job,
            event_type=JobEventType.FAILED,
            level=LogLevel.ERROR,
            message=sanitized_err,
            worker_id=worker_id or job.worker_id,
            payload={"error_code": job.error_code},
        )
    elif target_status == JobStatus.CANCELLED:
        job.finished_at = now
        job.lease_expires_at = None
        append_job_event(
            db,
            job,
            event_type=JobEventType.CANCELLED,
            level=LogLevel.WARNING,
            message=error_message or "Job cancelled by user",
            worker_id=worker_id or job.worker_id,
        )
    elif target_status == JobStatus.TIMEOUT:
        job.finished_at = now
        job.lease_expires_at = None
        job.error_code = error_code or "EXECUTION_TIMEOUT"
        timeout_msg = error_message or f"Job exceeded timeout of {job.timeout_seconds}s"
        job.error_message = timeout_msg
        append_job_event(
            db,
            job,
            event_type=JobEventType.TIMEOUT,
            level=LogLevel.ERROR,
            message=timeout_msg,
            worker_id=worker_id or job.worker_id,
        )
    elif target_status == JobStatus.QUEUED:
        # Retry / recovery back to queue
        job.worker_id = None
        job.lease_expires_at = None
        job.queued_at = now
        append_job_event(
            db,
            job,
            event_type=JobEventType.RETRY,
            level=LogLevel.WARNING,
            message=error_message or "Job requeued after worker failure",
        )
    return job


def recover_stale_jobs_and_workers(db: Session) -> dict[str, int]:
    """Detect timed-out workers, expired job leases, and execution timeouts."""
    now = utcnow()
    settings = get_settings()
    workers_marked_offline = 0
    jobs_requeued = 0
    jobs_timed_out = 0
    jobs_failed = 0

    hb_cutoff = now - timedelta(seconds=settings.worker_heartbeat_timeout_seconds)
    stale_workers = (
        db.execute(
            select(Worker).where(
                Worker.status.in_((WorkerStatus.ONLINE, WorkerStatus.BUSY, WorkerStatus.DEGRADED)),
                Worker.last_heartbeat_at.is_not(None),
                Worker.last_heartbeat_at < hb_cutoff,
            )
        )
        .scalars()
        .all()
    )
    for worker in stale_workers:
        worker.status = WorkerStatus.OFFLINE
        workers_marked_offline += 1

    active_jobs = (
        db.execute(select(EdaJob).where(EdaJob.status.in_((JobStatus.CLAIMED, JobStatus.RUNNING))))
        .scalars()
        .all()
    )
    for job in active_jobs:
        # Execution timeout check
        ref_start = job.started_at or job.claimed_at
        if ref_start is not None:
            ref_aware = ref_start if ref_start.tzinfo else ref_start.replace(tzinfo=now.tzinfo)
            if (now - ref_aware).total_seconds() > job.timeout_seconds:
                transition_job_status(
                    db,
                    job,
                    target_status=JobStatus.TIMEOUT,
                    error_message=f"Job exceeded timeout of {job.timeout_seconds} seconds",
                )
                jobs_timed_out += 1
                continue

        # Worker lease expiry / crash recovery
        if job.lease_expires_at is not None:
            lease_aware = (
                job.lease_expires_at
                if job.lease_expires_at.tzinfo
                else job.lease_expires_at.replace(tzinfo=now.tzinfo)
            )
            if now > lease_aware:
                append_job_event(
                    db,
                    job,
                    event_type=JobEventType.WORKER_LOST,
                    level=LogLevel.WARNING,
                    message="Worker lease expired; attempting recovery",
                    worker_id=job.worker_id,
                )
                if job.retry_count < job.max_retries:
                    job.retry_count += 1
                    transition_job_status(
                        db,
                        job,
                        target_status=JobStatus.QUEUED,
                        error_message=(
                            f"Requeued for retry {job.retry_count}/{job.max_retries} "
                            "after worker loss"
                        ),
                    )
                    jobs_requeued += 1
                else:
                    transition_job_status(
                        db,
                        job,
                        target_status=JobStatus.FAILED,
                        error_code="WORKER_LOST",
                        error_message="Worker lost and maximum retries exhausted",
                    )
                    jobs_failed += 1

    return {
        "workers_marked_offline": workers_marked_offline,
        "jobs_requeued": jobs_requeued,
        "jobs_timed_out": jobs_timed_out,
        "jobs_failed": jobs_failed,
    }


def store_job_artifact(
    db: Session,
    *,
    job: EdaJob,
    name: str,
    data: bytes,
    content_type: str = "application/json",
    artifact_type: str = "report",
    metadata_json: dict[str, Any] | None = None,
) -> Artifact:
    settings = get_settings()
    if len(data) > settings.max_upload_bytes:
        raise AppError(
            413,
            "ARTIFACT_TOO_LARGE",
            f"Artifact exceeds maximum size of {settings.max_upload_bytes} bytes",
        )
    safe_name = name.replace("\\", "/").split("/")[-1][:255] or "artifact.bin"
    artifact_id = uuid.uuid4()
    storage_key = build_artifact_storage_key(
        job.organization_id, job.project_id, job.id, artifact_id
    )
    stored = get_storage().put_bytes(storage_key, data, content_type)
    artifact = Artifact(
        id=artifact_id,
        job_id=job.id,
        project_id=job.project_id,
        organization_id=job.organization_id,
        name=safe_name,
        artifact_type=artifact_type,
        content_type=content_type,
        size_bytes=stored.size_bytes,
        sha256_hash=stored.sha256_hash,
        storage_bucket=stored.bucket,
        storage_key=stored.key,
        metadata_json=metadata_json or {},
    )
    db.add(artifact)
    db.flush()
    return artifact


def execute_reference_job_inline(
    db: Session, job_id: uuid.UUID, worker: Worker | None = None
) -> EdaJob:
    """Execute a queued REFERENCE job synchronously (used by Celery eager/local worker runs)."""
    from reference_worker.task import run_manifest_digest

    job = db.get(EdaJob, job_id)
    if job is None:
        raise AppError(404, "JOB_NOT_FOUND", "Job not found")
    if job.status in TERMINAL_JOB_STATUSES:
        return job

    revision = db.get(DesignRevision, job.revision_id)
    if revision is None:
        return transition_job_status(
            db,
            job,
            target_status=JobStatus.FAILED,
            error_code="REVISION_MISSING",
            error_message="Referenced design revision could not be loaded",
        )

    if job.status == JobStatus.QUEUED:
        transition_job_status(
            db, job, target_status=JobStatus.CLAIMED, worker_id=worker.id if worker else None
        )
    if worker is not None:
        job.worker_id = worker.id
    if job.status == JobStatus.CLAIMED:
        transition_job_status(
            db, job, target_status=JobStatus.RUNNING, worker_id=worker.id if worker else None
        )
    db.commit()

    storage = get_storage()
    files = (
        db.execute(
            select(SourceFile)
            .where(SourceFile.revision_id == revision.id)
            .order_by(SourceFile.relative_path)
        )
        .scalars()
        .all()
    )
    staged: dict[str, bytes] = {}
    for sf in files:
        staged[sf.relative_path] = storage.get_bytes(sf.storage_key)

    result = run_manifest_digest(
        job_id=str(job.id),
        revision_id=str(revision.id),
        manifest=revision.manifest_json or {},
        manifest_hash=revision.manifest_hash,
        staged_files=staged,
        task_name=str(job.config_json.get("task_name", "manifest_digest")),
        isolation_mode="restricted_local",
    )
    for line in result.logs:
        append_job_event(
            db,
            job,
            event_type=JobEventType.LOG,
            level=LogLevel.ERROR if line.startswith("ERROR:") else LogLevel.INFO,
            message=line,
            worker_id=worker.id if worker else None,
        )

    if result.success and result.artifact_bytes is not None:
        store_job_artifact(
            db,
            job=job,
            name=result.artifact_name,
            data=result.artifact_bytes,
            content_type="application/json",
            artifact_type="reference_report",
            metadata_json={
                "task": result.summary.get("task"),
                "isolation_mode": "restricted_local",
            },
        )
        transition_job_status(
            db,
            job,
            target_status=JobStatus.SUCCESS,
            worker_id=worker.id if worker else None,
            result_json=result.summary,
        )
    else:
        transition_job_status(
            db,
            job,
            target_status=JobStatus.FAILED,
            worker_id=worker.id if worker else None,
            error_code="REFERENCE_EXECUTION_FAILED",
            error_message=result.error_message or "Reference task failed",
            result_json=result.summary,
        )
    db.commit()
    return job
