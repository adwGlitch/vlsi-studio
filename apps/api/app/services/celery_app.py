"""Celery application wiring Redis broker/backend and reference task dispatch."""

from __future__ import annotations

import contextlib
import inspect
import json
import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import redis
from celery import Celery
from sqlalchemy import and_, or_, select

from app.config import get_settings
from app.database import get_session_factory, utcnow
from app.models import EdaJob, JobStatus, WorkerType
from app.services.job_service import (
    _target_worker_type_clause,
    execute_reference_job_inline,
    is_cloud_dispatch_target,
    recover_stale_jobs_and_workers,
)
from app.services.storage_cleanup import replay_pending_storage_cleanups

logger = logging.getLogger("vlsi.celery")

RECOVERY_LOCK_KEY = "vlsi:recovery:lock"
STORAGE_CLEANUP_LOCK_KEY = "vlsi:storage_cleanup:lock"
RECOVERY_LAST_RUN_KEY = "vlsi:recovery:last_run"
STRANDED_JOB_REENQUEUE_PREFIX = "vlsi:job:reenqueue:"
STRANDED_JOB_SCAN_LIMIT = 50
STRANDED_JOB_MAX_INSPECT = 250
_RELEASE_LOCK_LUA = (
    'if redis.call("get", KEYS[1]) == ARGV[1] then '
    'return redis.call("del", KEYS[1]) '
    "else return 0 end"
)
_RECORD_HEARTBEAT_LUA = (
    'if redis.call("get", KEYS[1]) == ARGV[1] then '
    'redis.call("set", KEYS[2], ARGV[2], "EX", tonumber(ARGV[3])) '
    "return 1 "
    "else return 0 end"
)

settings = get_settings()

celery_app = Celery(
    "vlsi_studio",
    broker=settings.celery_broker_url,
    backend=settings.celery_result_backend,
)

celery_app.conf.update(
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    task_acks_late=True,
    worker_prefetch_multiplier=1,
    task_track_started=True,
    task_always_eager=settings.celery_task_always_eager,
    task_eager_propagates=False,
    broker_connection_retry_on_startup=True,
    broker_connection_max_retries=5,
    broker_transport_options={"socket_connect_timeout": 5, "socket_timeout": None},
    timezone="UTC",
    enable_utc=True,
    beat_schedule={
        "recover-stale-jobs-and-workers": {
            "task": "vlsi.jobs.recover_stale",
            "schedule": float(settings.recovery_interval_seconds),
            "options": {"expires": max(settings.recovery_interval_seconds - 1, 5)},
        },
    },
)


def _release_recovery_lock(client: Any, key: str, token: str) -> bool:
    """Release Redis recovery lock only when owned by token."""
    try:
        return bool(client.eval(_RELEASE_LOCK_LUA, 1, key, token))
    except Exception as exc:
        logger.warning("Failed to release recovery lock %s (%s)", key, type(exc).__name__)
        return False


@celery_app.task(name="vlsi.jobs.execute_reference", bind=True, max_retries=0)
def execute_reference_task(self, job_id: str) -> dict[str, str]:
    db = get_session_factory()()
    try:
        job = execute_reference_job_inline(db, uuid.UUID(job_id))
        return {"job_id": str(job.id), "status": job.status.value}
    finally:
        db.close()


@celery_app.task(name="vlsi.jobs.recover_stale")
def recover_stale_task() -> dict[str, int]:
    cfg = get_settings()
    skipped_summary = {
        "skipped": 1,
        "workers_marked_offline": 0,
        "jobs_requeued": 0,
        "jobs_timed_out": 0,
        "jobs_failed": 0,
    }
    redis_client: Any | None = None
    lock_token: str | None = None
    lock_acquired = False

    if cfg.event_bus_backend == "redis":
        try:
            redis_client = redis.Redis.from_url(
                cfg.redis_url, socket_connect_timeout=2, socket_timeout=2
            )
            lock_token = uuid.uuid4().hex
            acquired = redis_client.set(
                RECOVERY_LOCK_KEY,
                lock_token,
                nx=True,
                ex=cfg.recovery_lock_ttl_seconds,
            )
            if not acquired:
                logger.info("Skipping overlapping stale recovery tick; lock is held")
                with contextlib.suppress(Exception):
                    redis_client.close()
                redis_client = None
                return skipped_summary
            lock_acquired = True
        except Exception as exc:
            logger.warning(
                "Skipping stale recovery tick because Redis lock failed (%s)",
                type(exc).__name__,
            )
            if redis_client is not None:
                with contextlib.suppress(Exception):
                    redis_client.close()
            return skipped_summary

    db = get_session_factory()()
    try:
        # Transaction 1: recover stale jobs/workers and release DB row locks BEFORE any S3 I/O.
        requeued_ids: list[uuid.UUID] = []
        summary = recover_stale_jobs_and_workers(
            db,
            organization_ids=None,
            include_global_workers=True,
            requeued_job_ids=requeued_ids,
        )
        db.commit()

        if requeued_ids:
            rows = db.execute(
                select(EdaJob.id, EdaJob.status, EdaJob.payload_json).where(
                    EdaJob.id.in_(requeued_ids)
                )
            ).all()
            db.commit()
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

        # Re-enqueue stranded QUEUED cloud/unpinned jobs (e.g., failed initial publish
        # during a transient Redis outage) with keyset pagination and bounded cooldowns.
        if redis_client is not None:
            cooldown_seconds = max(cfg.job_lease_seconds, 120)
            failure_cooldown_seconds = min(cooldown_seconds, 15)
            stranded_cutoff = utcnow() - timedelta(seconds=cooldown_seconds)
            cursor_queued_at: datetime | None = None
            cursor_id: uuid.UUID | None = None
            attempted = 0
            inspected = 0
            try:
                while attempted < STRANDED_JOB_SCAN_LIMIT and inspected < STRANDED_JOB_MAX_INSPECT:
                    batch_limit = min(STRANDED_JOB_SCAN_LIMIT, STRANDED_JOB_MAX_INSPECT - inspected)
                    stmt = (
                        select(EdaJob.id, EdaJob.queued_at, EdaJob.payload_json)
                        .where(
                            EdaJob.status == JobStatus.QUEUED,
                            EdaJob.worker_id.is_(None),
                            EdaJob.queued_at <= stranded_cutoff,
                            _target_worker_type_clause(WorkerType.CLOUD),
                        )
                        .order_by(EdaJob.queued_at.asc(), EdaJob.id.asc())
                        .limit(batch_limit)
                    )
                    if cursor_queued_at is not None and cursor_id is not None:
                        same_ts = and_(EdaJob.queued_at == cursor_queued_at, EdaJob.id > cursor_id)
                        stmt = stmt.where(or_(EdaJob.queued_at > cursor_queued_at, same_ts))
                    batch = db.execute(stmt).all()
                    db.commit()
                    if not batch:
                        break
                    for srow in batch:
                        inspected += 1
                        cursor_queued_at = srow.queued_at
                        cursor_id = srow.id
                        desired_type = (
                            srow.payload_json.get("target_worker_type")
                            if isinstance(srow.payload_json, dict)
                            else None
                        )
                        if not is_cloud_dispatch_target(desired_type):
                            continue
                        cooldown_key = f"{STRANDED_JOB_REENQUEUE_PREFIX}{srow.id}"
                        try:
                            in_cooldown = redis_client.get(cooldown_key) is not None
                        except Exception as exc:
                            logger.warning(
                                "Skipping stranded job %s re-enqueue cooldown check (%s)",
                                srow.id,
                                type(exc).__name__,
                            )
                            continue
                        if in_cooldown:
                            continue
                        attempted += 1
                        ok = enqueue_reference_job(srow.id)
                        ttl = cooldown_seconds if ok is not False else failure_cooldown_seconds
                        try:
                            redis_client.set(cooldown_key, "1", nx=True, ex=ttl)
                        except Exception as exc:
                            logger.warning(
                                "Failed to set re-enqueue cooldown for job %s (%s)",
                                srow.id,
                                type(exc).__name__,
                            )
                        if attempted >= STRANDED_JOB_SCAN_LIMIT:
                            break
            except Exception as exc:
                db.rollback()
                logger.warning("Stranded queued job scan failed (%s)", type(exc).__name__)

        if redis_client is not None and lock_token is not None:
            heartbeat = {
                "timestamp": datetime.now(UTC).isoformat(),
                "skipped": 0,
                "summary": summary,
                "storage_cleanup": {"scheduled": 1},
            }
            heartbeat_ttl = max(cfg.recovery_interval_seconds * 6, 86400)
            try:
                redis_client.eval(
                    _RECORD_HEARTBEAT_LUA,
                    2,
                    RECOVERY_LOCK_KEY,
                    RECOVERY_LAST_RUN_KEY,
                    lock_token,
                    json.dumps(heartbeat),
                    str(heartbeat_ttl),
                )
            except Exception as exc:
                logger.warning(
                    "Failed to record recovery heartbeat %s (%s)",
                    RECOVERY_LAST_RUN_KEY,
                    type(exc).__name__,
                )
            if lock_acquired:
                _release_recovery_lock(redis_client, RECOVERY_LOCK_KEY, lock_token)
                lock_acquired = False

        # Transaction 2: replay pending storage cleanups isolated from job recovery locks.
        cleanup_lock_token: str | None = None
        run_cleanup = True
        if redis_client is not None:
            try:
                cleanup_lock_token = uuid.uuid4().hex
                run_cleanup = bool(
                    redis_client.set(STORAGE_CLEANUP_LOCK_KEY, cleanup_lock_token, nx=True, ex=120)
                )
            except Exception as exc:
                logger.warning(
                    "Skipping storage cleanup replay lock error (%s)", type(exc).__name__
                )
                run_cleanup = False
                cleanup_lock_token = None
        if run_cleanup:
            try:
                if "limit" in inspect.signature(replay_pending_storage_cleanups).parameters:
                    replay_pending_storage_cleanups(db, limit=5)
                else:
                    replay_pending_storage_cleanups(db)
                db.commit()
            except Exception as exc:
                db.rollback()
                logger.warning("Storage cleanup replay failed (%s)", type(exc).__name__)
            finally:
                if redis_client is not None and cleanup_lock_token is not None:
                    _release_recovery_lock(
                        redis_client, STORAGE_CLEANUP_LOCK_KEY, cleanup_lock_token
                    )
        return summary
    finally:
        if lock_acquired and redis_client is not None and lock_token is not None:
            _release_recovery_lock(redis_client, RECOVERY_LOCK_KEY, lock_token)
        db.close()
        if redis_client is not None:
            with contextlib.suppress(Exception):
                redis_client.close()


def enqueue_reference_job(job_id: uuid.UUID) -> bool:
    """Dispatch a reference job to Celery when Redis broker is enabled; otherwise leave QUEUED."""
    cfg = get_settings()
    if cfg.celery_task_always_eager or cfg.event_bus_backend == "memory":
        return True
    try:
        execute_reference_task.apply_async(args=[str(job_id)], retry=False)  # type: ignore[attr-defined]
        return True
    except Exception as exc:
        # Leave job QUEUED without failing submit; recover_stale_task retries stranded jobs.
        logger.warning(
            "Celery enqueue failed for job %s (%s); job remains QUEUED", job_id, type(exc).__name__
        )
        return False
