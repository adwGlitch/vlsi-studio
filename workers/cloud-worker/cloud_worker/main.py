"""Cloud Celery worker entrypoint for VLSI Studio M1."""

from __future__ import annotations

import logging
import os

from app.services.celery_app import celery_app

logger = logging.getLogger("vlsi.cloud_worker")

__all__ = ["celery_app"]


def get_worker_profile() -> dict[str, str]:
    return {
        "worker_name": os.environ.get("VLSI_CLOUD_WORKER_NAME", "cloud-ref-worker-01"),
        "worker_type": "CLOUD",
        "execution_mode": os.environ.get("VLSI_REFERENCE_EXECUTION_MODE", "docker"),
    }
