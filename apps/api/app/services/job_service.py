"""Domain service for EDA job orchestration, events, recovery, and artifacts."""

from __future__ import annotations

import hashlib
import hmac
import uuid
from collections.abc import Collection
from datetime import timedelta
from typing import Any, cast

from sqlalchemy import func, or_, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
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
from app.services.state_machine import validate_job_transition
from app.services.storage import (
    StoredObject,
    build_artifact_storage_key,
    get_storage,
)
from vlsi_worker_common.security import redact_sensitive_text, validate_reference_task


def is_unique_constraint_violation(
    exc: IntegrityError,
    constraint_name: str,
    sqlite_needle: str | None = None,
) -> bool:
    """Return True only when an IntegrityError matches the target unique constraint."""
    orig = exc.orig
    if orig is None:
        return False
    pgcode = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
    diag = getattr(orig, "diag", None)
    constraint = getattr(diag, "constraint_name", None)
    if pgcode is not None:
        return pgcode == "23505" and constraint == constraint_name
    if sqlite_needle:
        return sqlite_needle in str(orig)
    return False


def compute_job_fencing_token(job: EdaJob, settings: Settings | None = None) -> str:
    """Compute an HMAC-SHA256 fencing token bound to a specific job claim."""
    cfg = settings or get_settings()
    claimed_iso = job.claimed_at.isoformat() if job.claimed_at else ""
    raw_message = f"vlsi:job-fence:{job.id}:{job.worker_id}:{job.retry_count}:{claimed_iso}"
    return hmac.new(
        cfg.jwt_secret_key.encode("utf-8"),
        raw_message.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def verify_job_fencing_token(
    job: EdaJob,
    token: str | None,
    settings: Settings | None = None,
) -> bool:
    """Verify a worker-supplied fencing token in constant time."""
    if not token:
        return False
    expected = compute_job_fencing_token(job, settings=settings)
    return hmac.compare_digest(expected.encode("utf-8"), token.encode("utf-8"))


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
        project_id=str(job.project_id),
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
    try:
        with db.begin_nested():
            db.add(job)
            db.flush()
    except IntegrityError as exc:
        if idempotency_key and is_unique_constraint_violation(
            exc,
            "uq_job_project_idempotency",
            "UNIQUE constraint failed: eda_jobs.project_id, eda_jobs.idempotency_key",
        ):
            existing = db.execute(
                select(EdaJob).where(
                    EdaJob.project_id == project.id,
                    EdaJob.idempotency_key == idempotency_key,
                )
            ).scalar_one_or_none()
            if existing is not None:
                return existing, True
        raise

    append_job_event(
        db,
        job,
        event_type=JobEventType.QUEUED,
        message=f"Job queued for revision '{revision.label}' (task={validated_task})",
        payload={"task_name": validated_task, "manifest_hash": revision.manifest_hash},
    )
    return job, False


def _reload_job(db: Session, job_id: uuid.UUID) -> EdaJob | None:
    return db.execute(
        select(EdaJob).where(EdaJob.id == job_id).execution_options(populate_existing=True)
    ).scalar_one_or_none()


def _lock_job(db: Session, job_id: uuid.UUID) -> EdaJob | None:
    query = select(EdaJob).where(EdaJob.id == job_id).execution_options(populate_existing=True)
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        query = query.with_for_update()
    return db.execute(query).scalar_one_or_none()


def is_cloud_dispatch_target(target_worker_type: object) -> bool:
    """Return True when a job target should be dispatched to the cloud Celery queue.

    Matches unpinned values (``None``, ``""``) and explicit ``WorkerType.CLOUD``
    (or its canonical ``"CLOUD"`` string), aligned with
    ``_target_worker_type_clause(WorkerType.CLOUD)``.
    """
    if target_worker_type is None:
        return True
    if isinstance(target_worker_type, WorkerType):
        return target_worker_type == WorkerType.CLOUD
    return isinstance(target_worker_type, str) and target_worker_type in (
        "",
        WorkerType.CLOUD.value,
    )


def _target_worker_type_clause(expected_worker_type: WorkerType) -> Any:
    """SQL predicate matching unpinned jobs or jobs pinned to expected_worker_type.

    Compatible with both PostgreSQL (JSONB) and SQLite (JSON).
    """
    target_expr = EdaJob.payload_json["target_worker_type"].as_string()
    return or_(
        target_expr.is_(None),
        target_expr == "",
        target_expr == expected_worker_type.value,
    )


def _atomic_claim_job(
    db: Session,
    job_id: uuid.UUID,
    *,
    worker_id: uuid.UUID | None,
    expected_worker_type: WorkerType | None = None,
    expected_organization_id: uuid.UUID | None = None,
    worker_name: str | None = None,
) -> EdaJob | None:
    """Atomically claim a QUEUED, unowned job via conditional SQL UPDATE.

    Returns the reloaded job and emits CLAIMED only when `rowcount == 1`;
    otherwise returns None without modifying state or emitting events.
    """
    settings = get_settings()
    now = utcnow()
    conditions = [
        EdaJob.id == job_id,
        EdaJob.status == JobStatus.QUEUED,
        EdaJob.worker_id.is_(None),
    ]
    if expected_worker_type is not None:
        conditions.append(_target_worker_type_clause(expected_worker_type))
    if expected_worker_type == WorkerType.SELF_HOSTED:
        if expected_organization_id is None:
            return None
        conditions.append(EdaJob.organization_id == expected_organization_id)

    result = cast(
        CursorResult[Any],
        db.execute(
            update(EdaJob)
            .where(*conditions)
            .values(
                status=JobStatus.CLAIMED,
                worker_id=worker_id,
                claimed_at=now,
                lease_expires_at=now + timedelta(seconds=settings.job_lease_seconds),
                updated_at=now,
            )
            .execution_options(synchronize_session=False)
        ),
    )
    if result.rowcount != 1:
        return None

    job = _reload_job(db, job_id)
    if job is None:
        return None

    if expected_worker_type is not None:
        worker_type_label = expected_worker_type.value
        if worker_name:
            message = f"Claimed by worker '{worker_name}' ({worker_type_label})"
            payload: dict[str, Any] = {
                "worker_name": worker_name,
                "worker_type": worker_type_label,
            }
        elif worker_id is not None:
            message = f"Claimed by worker {worker_id} ({worker_type_label})"
            payload = {"worker_type": worker_type_label}
        else:
            message = f"Claimed by {worker_type_label.lower()} worker ({worker_type_label})"
            payload = {"worker_type": worker_type_label}
    elif worker_name:
        message = f"Claimed by worker '{worker_name}'"
        payload = {"worker_name": worker_name}
    elif worker_id is not None:
        message = f"Claimed by worker {worker_id}"
        payload = {}
    else:
        message = "Claimed for execution"
        payload = {}

    append_job_event(
        db,
        job,
        event_type=JobEventType.CLAIMED,
        message=message,
        worker_id=worker_id,
        payload=payload,
    )
    return job


def claim_next_job(db: Session, worker: Worker) -> EdaJob | None:
    """Atomically claim the oldest eligible QUEUED job for a worker."""
    if worker.status in (WorkerStatus.OFFLINE, WorkerStatus.DRAINING):
        return None
    # Filter eligibility in SQL before LIMIT so ineligible rows never starve later jobs.
    # Future PG optimization: consider a partial functional index on
    # (status, organization_id, CAST((payload_json ->> 'target_worker_type') AS VARCHAR),
    # queued_at, id) WHERE status = 'QUEUED' AND worker_id IS NULL (no Alembic migration here).
    query = (
        select(EdaJob.id)
        .where(
            EdaJob.status == JobStatus.QUEUED,
            EdaJob.worker_id.is_(None),
            _target_worker_type_clause(worker.worker_type),
        )
        .order_by(EdaJob.queued_at.asc(), EdaJob.id.asc())
    )
    # Self-hosted workers may only claim jobs from their own organization.
    if worker.worker_type == WorkerType.SELF_HOSTED:
        if worker.organization_id is None:
            return None
        query = query.where(EdaJob.organization_id == worker.organization_id)

    if db.bind is not None and db.bind.dialect.name == "postgresql":
        # Lock a single row so concurrent PG workers never block/skip unclaimed rows.
        query = query.with_for_update(of=EdaJob, skip_locked=True)
        candidate_limit = 1
    else:
        candidate_limit = 20
    candidate_ids = db.execute(query.limit(candidate_limit)).scalars().all()
    for job_id in candidate_ids:
        claimed = _atomic_claim_job(
            db,
            job_id,
            worker_id=worker.id,
            expected_worker_type=worker.worker_type,
            expected_organization_id=worker.organization_id,
            worker_name=worker.name,
        )
        if claimed is not None:
            return claimed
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
        # Retry / recovery back to queue (clear attempt timestamps so retry gets fresh timeout)
        job.worker_id = None
        job.claimed_at = None
        job.started_at = None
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


def recover_stale_jobs_and_workers(
    db: Session,
    *,
    organization_ids: Collection[uuid.UUID] | None = None,
    include_global_workers: bool = False,
    requeued_job_ids: list[uuid.UUID] | None = None,
) -> dict[str, int]:
    """Detect timed-out workers, expired job leases, and execution timeouts.

    Passing ``organization_ids=None`` performs global recovery and is intended
    solely for trusted internal scheduler tasks. Tenant-facing callers must pass
    an explicit collection of authorized organization IDs (empty is fail-closed)
    with ``include_global_workers=False``.
    """
    org_id_set = set(organization_ids) if organization_ids is not None else None
    if org_id_set is not None and not org_id_set:
        return {
            "workers_marked_offline": 0,
            "jobs_requeued": 0,
            "jobs_timed_out": 0,
            "jobs_failed": 0,
        }

    now = utcnow()
    settings = get_settings()
    workers_marked_offline = 0
    jobs_requeued = 0
    jobs_timed_out = 0
    jobs_failed = 0

    hb_cutoff = now - timedelta(seconds=settings.worker_heartbeat_timeout_seconds)
    worker_query = (
        select(Worker)
        .where(
            Worker.status.in_((WorkerStatus.ONLINE, WorkerStatus.BUSY, WorkerStatus.DEGRADED)),
            Worker.last_heartbeat_at.is_not(None),
            Worker.last_heartbeat_at < hb_cutoff,
        )
        .order_by(Worker.id.asc())
        .execution_options(populate_existing=True)
    )
    if org_id_set is not None:
        if include_global_workers:
            worker_query = worker_query.where(
                or_(Worker.organization_id.in_(org_id_set), Worker.organization_id.is_(None))
            )
        else:
            worker_query = worker_query.where(Worker.organization_id.in_(org_id_set))
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        worker_query = worker_query.with_for_update()

    stale_workers = db.execute(worker_query).scalars().all()
    for worker in stale_workers:
        if (
            org_id_set is not None
            and worker.organization_id not in org_id_set
            and not (include_global_workers and worker.organization_id is None)
        ):
            continue
        if (
            worker.status not in (WorkerStatus.ONLINE, WorkerStatus.BUSY, WorkerStatus.DEGRADED)
            or worker.last_heartbeat_at is None
        ):
            continue
        worker.status = WorkerStatus.OFFLINE
        workers_marked_offline += 1

    active_jobs_query = select(EdaJob).where(
        EdaJob.status.in_((JobStatus.CLAIMED, JobStatus.RUNNING))
    )
    if org_id_set is not None:
        active_jobs_query = active_jobs_query.where(EdaJob.organization_id.in_(org_id_set))
    active_jobs_query = active_jobs_query.order_by(EdaJob.id.asc())
    active_jobs = db.execute(active_jobs_query).scalars().all()
    for candidate_job in active_jobs:
        # Re-read under row lock on PG so recovery cannot overwrite a job that just completed.
        job = _lock_job(db, candidate_job.id)
        if job is None or job.status not in (JobStatus.CLAIMED, JobStatus.RUNNING):
            continue
        if org_id_set is not None and job.organization_id not in org_id_set:
            continue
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
                    if requeued_job_ids is not None:
                        requeued_job_ids.append(job.id)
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
    artifact_id: uuid.UUID | None = None,
    stored: StoredObject | None = None,
) -> Artifact:
    settings = get_settings()
    if len(data) > settings.max_upload_bytes:
        raise AppError(
            413,
            "ARTIFACT_TOO_LARGE",
            f"Artifact exceeds maximum size of {settings.max_upload_bytes} bytes",
        )
    cleaned_name = "".join(ch for ch in name if ord(ch) >= 32 and ord(ch) != 127)
    safe_name = cleaned_name.replace("\\", "/").split("/")[-1][:255] or "artifact.bin"
    if stored is not None:
        if artifact_id is None:
            raise ValueError("artifact_id is required when stored is provided")
        expected_key = build_artifact_storage_key(
            job.organization_id, job.project_id, job.id, artifact_id
        )
        if stored.key != expected_key:
            raise ValueError("stored.key does not match expected artifact storage key")
        if len(data) != stored.size_bytes:
            raise ValueError("len(data) does not match stored.size_bytes")
        resolved_artifact_id = artifact_id
        resolved_stored = stored
    else:
        resolved_artifact_id = uuid.uuid4()
        storage_key = build_artifact_storage_key(
            job.organization_id, job.project_id, job.id, resolved_artifact_id
        )
        resolved_stored = get_storage().put_bytes(storage_key, data, content_type)
    artifact = Artifact(
        id=resolved_artifact_id,
        job_id=job.id,
        project_id=job.project_id,
        organization_id=job.organization_id,
        name=safe_name,
        artifact_type=artifact_type,
        content_type=content_type,
        size_bytes=resolved_stored.size_bytes,
        sha256_hash=resolved_stored.sha256_hash,
        storage_bucket=resolved_stored.bucket,
        storage_key=resolved_stored.key,
        metadata_json=metadata_json or {},
    )
    try:
        db.add(artifact)
        db.flush()
    except Exception:
        if stored is None:
            get_storage().delete_object_checked(resolved_stored.key)
        raise
    return artifact


def _is_fenced_owner(
    job: EdaJob | None,
    *,
    expected_status: JobStatus,
    owner_id: uuid.UUID | None,
    claim_retry_count: int,
    claim_claimed_at: Any,
) -> bool:
    return (
        job is not None
        and job.status == expected_status
        and job.worker_id == owner_id
        and job.retry_count == claim_retry_count
        and job.claimed_at == claim_claimed_at
    )


def execute_reference_job_inline(
    db: Session, job_id: uuid.UUID, worker: Worker | None = None
) -> EdaJob:
    """Execute a queued REFERENCE job synchronously (used by Celery eager/local worker runs)."""
    from reference_worker.task import run_manifest_digest

    owner_id = worker.id if worker is not None else None
    owner_type = worker.worker_type if worker is not None else WorkerType.CLOUD

    claimed = _atomic_claim_job(
        db,
        job_id,
        worker_id=owner_id,
        expected_worker_type=owner_type,
        expected_organization_id=worker.organization_id if worker is not None else None,
        worker_name=worker.name if worker is not None else None,
    )
    if claimed is None:
        existing = _reload_job(db, job_id)
        if existing is None:
            raise AppError(404, "JOB_NOT_FOUND", "Job not found")
        return existing

    # Persist ownership immediately and capture scalars before commit.
    claim_retry_count = claimed.retry_count
    claim_claimed_at = claimed.claimed_at
    claimed_revision_id = claimed.revision_id
    db.commit()

    revision = db.get(DesignRevision, claimed_revision_id)
    if revision is None:
        locked_job = _lock_job(db, job_id)
        if not _is_fenced_owner(
            locked_job,
            expected_status=JobStatus.CLAIMED,
            owner_id=owner_id,
            claim_retry_count=claim_retry_count,
            claim_claimed_at=claim_claimed_at,
        ):
            db.commit()
            return locked_job if locked_job is not None else claimed
        assert locked_job is not None
        transition_job_status(
            db,
            locked_job,
            target_status=JobStatus.FAILED,
            worker_id=owner_id,
            error_code="REVISION_MISSING",
            error_message="Referenced design revision could not be loaded",
        )
        db.commit()
        return locked_job

    run_started_at = utcnow()
    running_where = [
        EdaJob.id == job_id,
        EdaJob.status == JobStatus.CLAIMED,
        EdaJob.worker_id.is_(None) if owner_id is None else EdaJob.worker_id == owner_id,
        EdaJob.retry_count == claim_retry_count,
        (
            EdaJob.claimed_at.is_(None)
            if claim_claimed_at is None
            else EdaJob.claimed_at == claim_claimed_at
        ),
    ]
    start_result = cast(
        CursorResult[Any],
        db.execute(
            update(EdaJob)
            .where(*running_where)
            .values(
                status=JobStatus.RUNNING,
                started_at=func.coalesce(EdaJob.started_at, run_started_at),
                lease_expires_at=(
                    run_started_at + timedelta(seconds=get_settings().job_lease_seconds)
                ),
                updated_at=run_started_at,
            )
            .execution_options(synchronize_session=False)
        ),
    )
    if start_result.rowcount != 1:
        existing = _reload_job(db, job_id)
        db.commit()
        return existing if existing is not None else claimed

    job = _reload_job(db, job_id)
    if job is None:
        db.commit()
        return claimed
    job_org_id = job.organization_id
    job_project_id = job.project_id
    revision_id = revision.id
    manifest = revision.manifest_json or {}
    manifest_hash = revision.manifest_hash
    task_name = str(job.config_json.get("task_name", "manifest_digest"))
    append_job_event(
        db,
        job,
        event_type=JobEventType.STARTED,
        message="Job execution started",
        worker_id=owner_id,
    )
    db.commit()

    file_rows = db.execute(
        select(SourceFile.relative_path, SourceFile.storage_key)
        .where(SourceFile.revision_id == revision_id)
        .order_by(SourceFile.relative_path)
    ).all()
    # Close read transaction before staging/executing so no idle-in-transaction lock stays open.
    db.commit()

    preuploaded: tuple[uuid.UUID, StoredObject] | None = None
    try:
        storage = get_storage()
        staged: dict[str, bytes] = {}
        for rel_path, storage_key in file_rows:
            staged[rel_path] = storage.get_bytes(storage_key)

        result = run_manifest_digest(
            job_id=str(job_id),
            revision_id=str(revision_id),
            manifest=manifest,
            manifest_hash=manifest_hash,
            staged_files=staged,
            task_name=task_name,
            isolation_mode="restricted_local",
        )

        if result.success and result.artifact_bytes is not None:
            if len(result.artifact_bytes) > get_settings().max_upload_bytes:
                raise AppError(
                    413,
                    "ARTIFACT_TOO_LARGE",
                    f"Artifact exceeds maximum size of {get_settings().max_upload_bytes} bytes",
                )
            artifact_id = uuid.uuid4()
            art_key = build_artifact_storage_key(job_org_id, job_project_id, job_id, artifact_id)
            stored_artifact = storage.put_bytes(art_key, result.artifact_bytes, "application/json")
            preuploaded = (artifact_id, stored_artifact)
    except Exception as exc:
        locked_job = _lock_job(db, job_id)
        if not _is_fenced_owner(
            locked_job,
            expected_status=JobStatus.RUNNING,
            owner_id=owner_id,
            claim_retry_count=claim_retry_count,
            claim_claimed_at=claim_claimed_at,
        ):
            db.commit()
            return locked_job if locked_job is not None else job
        assert locked_job is not None
        err_msg = f"Execution failed: {type(exc).__name__}"
        append_job_event(
            db,
            locked_job,
            event_type=JobEventType.LOG,
            level=LogLevel.ERROR,
            message=err_msg,
            worker_id=owner_id,
        )
        transition_job_status(
            db,
            locked_job,
            target_status=JobStatus.FAILED,
            worker_id=owner_id,
            error_code="REFERENCE_EXECUTION_FAILED",
            error_message=err_msg,
        )
        db.commit()
        return locked_job

    locked_job = _lock_job(db, job_id)
    if not _is_fenced_owner(
        locked_job,
        expected_status=JobStatus.RUNNING,
        owner_id=owner_id,
        claim_retry_count=claim_retry_count,
        claim_claimed_at=claim_claimed_at,
    ):
        db.commit()
        if preuploaded is not None:
            get_storage().delete_object_checked(preuploaded[1].key)
        return locked_job if locked_job is not None else job
    assert locked_job is not None

    try:
        for line in result.logs:
            append_job_event(
                db,
                locked_job,
                event_type=JobEventType.LOG,
                level=LogLevel.ERROR if line.startswith("ERROR:") else LogLevel.INFO,
                message=line,
                worker_id=owner_id,
            )

        if result.success and result.artifact_bytes is not None and preuploaded is not None:
            artifact_id, stored_artifact = preuploaded
            store_job_artifact(
                db,
                job=locked_job,
                name=result.artifact_name,
                data=result.artifact_bytes,
                content_type="application/json",
                artifact_type="reference_report",
                metadata_json={
                    "task": result.summary.get("task"),
                    "isolation_mode": "restricted_local",
                },
                artifact_id=artifact_id,
                stored=stored_artifact,
            )
            transition_job_status(
                db,
                locked_job,
                target_status=JobStatus.SUCCESS,
                worker_id=owner_id,
                result_json=result.summary,
            )
        else:
            transition_job_status(
                db,
                locked_job,
                target_status=JobStatus.FAILED,
                worker_id=owner_id,
                error_code="REFERENCE_EXECUTION_FAILED",
                error_message=result.error_message or "Reference task failed",
                result_json=result.summary,
            )
        db.commit()
    except Exception:
        db.rollback()
        if preuploaded is not None:
            get_storage().delete_object_checked(preuploaded[1].key)
        raise
    return locked_job
