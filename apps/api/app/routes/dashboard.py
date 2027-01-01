"""Dashboard summary and open-source EDA engine catalog endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies import get_current_user
from app.models import (
    DesignRevision,
    EdaJob,
    JobStatus,
    OrganizationMember,
    Project,
    User,
    Worker,
    WorkerStatus,
)
from app.routes.projects import _enrich_project
from app.schemas.contracts import DashboardSummaryResponse, JobResponse, WorkerResponse
from app.security.rbac import get_project_role
from vlsi_engines.catalog import get_engine_catalog

router = APIRouter(tags=["dashboard"])


@router.get("/dashboard/summary", response_model=DashboardSummaryResponse)
def dashboard_summary(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> DashboardSummaryResponse:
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
        return DashboardSummaryResponse(
            total_projects=0,
            total_revisions=0,
            total_jobs=0,
            jobs_by_status={s.value: 0 for s in JobStatus},
            workers_online=0,
            workers_total=0,
            recent_projects=[],
            recent_jobs=[],
            workers=[],
        )

    all_projects = (
        db.execute(
            select(Project)
            .where(Project.organization_id.in_(org_ids))
            .order_by(Project.updated_at.desc())
        )
        .scalars()
        .all()
    )
    visible_projects = [
        p for p in all_projects if get_project_role(db, p, current_user.id) is not None
    ]
    visible_ids = [p.id for p in visible_projects]

    total_revisions = 0
    total_jobs = 0
    jobs_by_status = {s.value: 0 for s in JobStatus}
    recent_jobs: list[JobResponse] = []

    if visible_ids:
        total_revisions = db.execute(
            select(func.count(DesignRevision.id)).where(DesignRevision.project_id.in_(visible_ids))
        ).scalar_one()
        total_jobs = db.execute(
            select(func.count(EdaJob.id)).where(EdaJob.project_id.in_(visible_ids))
        ).scalar_one()
        grouped = db.execute(
            select(EdaJob.status, func.count(EdaJob.id))
            .where(EdaJob.project_id.in_(visible_ids))
            .group_by(EdaJob.status)
        ).all()
        for status_enum, count in grouped:
            jobs_by_status[status_enum.value] = count
        recent_job_rows = (
            db.execute(
                select(EdaJob)
                .where(EdaJob.project_id.in_(visible_ids))
                .order_by(EdaJob.created_at.desc())
                .limit(8)
            )
            .scalars()
            .all()
        )
        recent_jobs = [JobResponse.model_validate(j) for j in recent_job_rows]

    worker_rows = (
        db.execute(
            select(Worker)
            .where(or_(Worker.organization_id.is_(None), Worker.organization_id.in_(org_ids)))
            .order_by(Worker.name.asc())
        )
        .scalars()
        .all()
    )
    workers_online = sum(
        1 for w in worker_rows if w.status in (WorkerStatus.ONLINE, WorkerStatus.BUSY)
    )

    return DashboardSummaryResponse(
        total_projects=len(visible_projects),
        total_revisions=total_revisions,
        total_jobs=total_jobs,
        jobs_by_status=jobs_by_status,
        workers_online=workers_online,
        workers_total=len(worker_rows),
        recent_projects=[_enrich_project(db, p, current_user.id) for p in visible_projects[:6]],
        recent_jobs=recent_jobs,
        workers=[WorkerResponse.model_validate(w) for w in worker_rows],
    )


@router.get("/engines")
def list_engines() -> list[dict[str, object]]:
    """Return the verified catalog of planned open-source EDA engine integrations."""
    return get_engine_catalog()
