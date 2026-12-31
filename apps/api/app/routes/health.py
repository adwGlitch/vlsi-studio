"""Health, readiness, and basic Prometheus-compatible metrics endpoints."""

from __future__ import annotations

import contextlib
import json
from datetime import UTC, datetime
from typing import Any

import redis
from fastapi import APIRouter, Depends, Response
from fastapi.responses import JSONResponse
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.database import get_db, utcnow
from app.models import EdaJob, Project, User, Worker, WorkerStatus
from app.schemas.contracts import HealthResponse, ReadinessDependency, ReadinessResponse
from app.services.celery_app import RECOVERY_LAST_RUN_KEY
from app.services.storage import get_storage

router = APIRouter(tags=["health"])


def _read_recovery_heartbeat(
    settings: Settings,
) -> tuple[str, dict[str, Any] | None, datetime | None]:
    if settings.event_bus_backend == "memory":
        return "local_eager_mode", None, None

    client: Any | None = None
    try:
        client = redis.Redis.from_url(
            settings.redis_url, socket_connect_timeout=2, socket_timeout=2
        )
        raw = client.get(RECOVERY_LAST_RUN_KEY)
    except Exception:
        return "unavailable", None, None
    finally:
        if client is not None:
            with contextlib.suppress(Exception):
                client.close()

    if raw is None:
        return "unknown", None, None

    try:
        text_val = raw.decode("utf-8") if isinstance(raw, (bytes, bytearray)) else str(raw)
        payload = json.loads(text_val)
    except Exception:
        return "unknown", None, None

    if not isinstance(payload, dict):
        return "unknown", None, None

    raw_ts = payload.get("timestamp")
    parsed_ts: datetime | None = None
    if isinstance(raw_ts, str):
        try:
            parsed_ts = datetime.fromisoformat(raw_ts.replace("Z", "+00:00"))
            if parsed_ts.tzinfo is None:
                parsed_ts = parsed_ts.replace(tzinfo=UTC)
        except ValueError:
            parsed_ts = None

    if parsed_ts is None:
        return "unknown", payload, None

    age_seconds = max((utcnow() - parsed_ts).total_seconds(), 0.0)
    stale_after = max(settings.recovery_interval_seconds * 3, 90)
    status = "ok" if age_seconds <= stale_after else "stale"
    return status, payload, parsed_ts


@router.get("/health", response_model=HealthResponse)
def health(settings: Settings = Depends(get_settings)) -> HealthResponse:
    return HealthResponse(
        status="ok",
        service=settings.app_name,
        version=settings.app_version,
        environment=settings.env,
        timestamp=utcnow(),
    )


@router.get("/health/ready", response_model=ReadinessResponse)
def readiness(
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
):
    deps: dict[str, ReadinessDependency] = {}
    all_ok = True

    # Database check
    try:
        db.execute(text("SELECT 1"))
        deps["database"] = ReadinessDependency(
            status="ok", backend=db.bind.dialect.name if db.bind else "unknown"
        )
    except Exception as exc:
        all_ok = False
        deps["database"] = ReadinessDependency(status="error", detail=type(exc).__name__)

    # Storage check
    try:
        ok, detail = get_storage().healthcheck()
        deps["storage"] = ReadinessDependency(
            status="ok" if ok else "error", backend=settings.storage_backend, detail=detail
        )
        if not ok:
            all_ok = False
    except Exception as exc:
        all_ok = False
        deps["storage"] = ReadinessDependency(
            status="error", backend=settings.storage_backend, detail=type(exc).__name__
        )

    # Redis check (required when Redis event bus or non-eager Celery is enabled)
    if settings.event_bus_backend == "redis" or not settings.celery_task_always_eager:
        try:
            client = redis.Redis.from_url(settings.redis_url, socket_connect_timeout=2)
            client.ping()
            client.close()
            deps["redis"] = ReadinessDependency(status="ok", backend="redis")
        except Exception as exc:
            all_ok = False
            deps["redis"] = ReadinessDependency(
                status="error", backend="redis", detail=type(exc).__name__
            )
    else:
        deps["redis"] = ReadinessDependency(
            status="ok", backend="memory", detail="local_eager_mode"
        )

    payload = ReadinessResponse(
        status="ready" if all_ok else "not_ready",
        dependencies=deps,
        timestamp=utcnow(),
    )
    if not all_ok:
        return JSONResponse(status_code=503, content=payload.model_dump(mode="json"))
    return payload


@router.get("/health/recovery")
def recovery_health(settings: Settings = Depends(get_settings)) -> dict[str, Any]:
    status, heartbeat, parsed_ts = _read_recovery_heartbeat(settings)
    scheduler = "memory" if settings.event_bus_backend == "memory" else "celery_beat"
    age_seconds: float | None = None
    if parsed_ts is not None:
        age_seconds = round(max((utcnow() - parsed_ts).total_seconds(), 0.0), 2)

    last_summary = (
        heartbeat.get("summary")
        if heartbeat is not None and isinstance(heartbeat.get("summary"), dict)
        else None
    )
    last_storage_cleanup = (
        heartbeat.get("storage_cleanup")
        if heartbeat is not None and isinstance(heartbeat.get("storage_cleanup"), dict)
        else None
    )
    return {
        "status": status,
        "scheduler": scheduler,
        "interval_seconds": settings.recovery_interval_seconds,
        "last_run_at": parsed_ts.isoformat() if parsed_ts is not None else None,
        "age_seconds": age_seconds,
        "last_summary": last_summary,
        "last_storage_cleanup": last_storage_cleanup,
    }


@router.get("/metrics", include_in_schema=True)
def metrics(
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> Response:
    users = db.execute(select(func.count(User.id))).scalar_one()
    projects = db.execute(select(func.count(Project.id))).scalar_one()
    workers_online = db.execute(
        select(func.count(Worker.id)).where(Worker.status == WorkerStatus.ONLINE)
    ).scalar_one()
    job_counts = db.execute(
        select(EdaJob.status, func.count(EdaJob.id)).group_by(EdaJob.status)
    ).all()
    lines = [
        "# HELP vlsi_users_total Total registered users",
        "# TYPE vlsi_users_total gauge",
        f"vlsi_users_total {users}",
        "# HELP vlsi_projects_total Total projects",
        "# TYPE vlsi_projects_total gauge",
        f"vlsi_projects_total {projects}",
        "# HELP vlsi_workers_online Online workers",
        "# TYPE vlsi_workers_online gauge",
        f"vlsi_workers_online {workers_online}",
        "# HELP vlsi_jobs_total Jobs by status",
        "# TYPE vlsi_jobs_total gauge",
    ]
    for status_enum, count in job_counts:
        lines.append(f'vlsi_jobs_total{{status="{status_enum.value}"}} {count}')

    _, _, parsed_ts = _read_recovery_heartbeat(settings)
    if parsed_ts is not None:
        lines.extend(
            [
                (
                    "# HELP vlsi_recovery_last_run_timestamp_seconds "
                    "Unix timestamp of last recovery run"
                ),
                "# TYPE vlsi_recovery_last_run_timestamp_seconds gauge",
                f"vlsi_recovery_last_run_timestamp_seconds {parsed_ts.timestamp():.3f}",
            ]
        )

    return Response(content="\n".join(lines) + "\n", media_type="text/plain; version=0.0.4")
