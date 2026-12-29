"""Celery application wiring Redis broker/backend and reference task dispatch."""

from __future__ import annotations

import logging
import uuid

from celery import Celery

from app.config import get_settings
from app.database import get_session_factory
from app.services.job_service import execute_reference_job_inline, recover_stale_jobs_and_workers

logger = logging.getLogger("vlsi.celery")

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
)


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
    db = get_session_factory()()
    try:
        summary = recover_stale_jobs_and_workers(db)
        db.commit()
        return summary
    finally:
        db.close()


def enqueue_reference_job(job_id: uuid.UUID) -> None:
    """Dispatch a reference job to Celery when Redis broker is enabled; otherwise leave QUEUED."""
    cfg = get_settings()
    if cfg.celery_task_always_eager or cfg.event_bus_backend == "memory":
        return
    try:
        execute_reference_task.apply_async(args=[str(job_id)], retry=False)  # type: ignore[attr-defined]
    except Exception as exc:
        # Leave job QUEUED so cloud worker or self-hosted polling agent picks it up safely.
        logger.warning(
            "Celery enqueue failed for job %s (%s); job remains QUEUED", job_id, type(exc).__name__
        )
