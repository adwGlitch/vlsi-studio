"""PDK configuration registry endpoints (open presets + org-private local-only PDKs)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request, status
from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies import get_current_user, require_csrf_header
from app.errors import AppError
from app.models import OrganizationMember, PdkConfiguration, Role, User
from app.schemas.contracts import PdkCreateRequest, PdkResponse
from app.security.rbac import require_org_role
from app.services.audit import record_audit_log
from app.services.job_service import is_unique_constraint_violation

router = APIRouter(prefix="/pdks", tags=["pdks"])


@router.get("", response_model=list[PdkResponse])
def list_pdks(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> list[PdkResponse]:
    org_ids = list(
        db.execute(
            select(OrganizationMember.organization_id).where(
                OrganizationMember.user_id == current_user.id
            )
        )
        .scalars()
        .all()
    )
    filters = [PdkConfiguration.organization_id.is_(None)]
    if org_ids:
        filters.append(PdkConfiguration.organization_id.in_(org_ids))
    rows = (
        db.execute(
            select(PdkConfiguration).where(or_(*filters)).order_by(PdkConfiguration.name.asc())
        )
        .scalars()
        .all()
    )
    return [PdkResponse.model_validate(r) for r in rows]


@router.post(
    "",
    response_model=PdkResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_csrf_header)],
)
def create_pdk(
    body: PdkCreateRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> PdkResponse:
    if body.organization_id is None:
        raise AppError(403, "FORBIDDEN", "Users may only register PDKs scoped to an organization")
    require_org_role(db, body.organization_id, current_user.id, Role.ADMIN)

    exists = db.execute(
        select(PdkConfiguration).where(
            PdkConfiguration.organization_id == body.organization_id,
            PdkConfiguration.slug == body.slug,
        )
    ).scalar_one_or_none()
    if exists is not None:
        raise AppError(
            409, "PDK_EXISTS", f"PDK slug '{body.slug}' already exists in this organization"
        )

    pdk = PdkConfiguration(
        organization_id=body.organization_id,
        name=body.name.strip(),
        slug=body.slug,
        process_node_nm=body.process_node_nm,
        version=body.version,
        source_repo=body.source_repo,
        license_spdx=body.license_spdx,
        is_private=body.is_private,
        is_local_only=body.is_local_only,
        config_json=body.config_json,
    )
    try:
        db.add(pdk)
        record_audit_log(
            db,
            action="pdk.create",
            resource_type="pdk",
            resource_id=body.slug,
            organization_id=body.organization_id,
            actor_user_id=current_user.id,
            request=request,
            details={"is_private": body.is_private, "is_local_only": body.is_local_only},
        )
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        if is_unique_constraint_violation(
            exc,
            "uq_pdk_org_slug",
            "UNIQUE constraint failed: pdk_configurations.organization_id, pdk_configurations.slug",
        ):
            raise AppError(
                409, "PDK_EXISTS", f"PDK slug '{body.slug}' already exists in this organization"
            ) from exc
        raise
    db.refresh(pdk)
    return PdkResponse.model_validate(pdk)
