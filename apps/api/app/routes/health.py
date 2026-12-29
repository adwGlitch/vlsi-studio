"""Health, readiness, and basic Prometheus-compatible metrics endpoints."""

from __future__ import annotations

import redis
from fastapi import APIRouter, Depends, Response
from fastapi.responses import JSONResponse
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.database import get_db, utcnow
from app.models import EdaJob, Project, User, Worker, WorkerStatus
from app.schemas.contracts import HealthResponse, ReadinessDependency, ReadinessResponse
from app.services.storage import get_storage

router = APIRouter(tags=["health"])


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


@router.get("/metrics", include_in_schema=True)
def metrics(db: Session = Depends(get_db)) -> Response:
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
    return Response(content="\n".join(lines) + "\n", media_type="text/plain; version=0.0.4")
