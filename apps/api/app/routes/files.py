"""Source file upload, metadata listing, and verified download endpoints."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, File, Form, Request, Response, UploadFile, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.database import get_db
from app.dependencies import get_current_user, require_csrf_header
from app.errors import AppError
from app.models import DesignRevision, Project, RevisionStatus, Role, SourceFile, User
from app.schemas.contracts import PaginatedResponse, SourceFileResponse
from app.security.rbac import require_project_role
from app.services.audit import record_audit_log
from app.services.storage import (
    build_source_storage_key,
    get_storage,
    validate_and_normalize_relative_path,
)

router = APIRouter(tags=["files"])

ALLOWED_FILE_KINDS = frozenset(
    {"rtl", "testbench", "constraint", "config", "netlist", "script", "doc", "other"}
)


def _infer_file_kind(path: str) -> str:
    lower = path.lower()
    if lower.endswith((".v", ".sv", ".vh", ".svh", ".vhd", ".vhdl")):
        return "tb" if "tb" in lower else "rtl"
    if lower.endswith((".sdc", ".xdc", ".pcf")):
        return "constraint"
    if lower.endswith((".json", ".yaml", ".yml", ".toml", ".cfg")):
        return "config"
    if lower.endswith((".tcl", ".py", ".sby")):
        return "script"
    if lower.endswith((".md", ".txt")):
        return "doc"
    return "other"


@router.post(
    "/revisions/{revision_id}/files",
    response_model=SourceFileResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_csrf_header)],
)
async def upload_revision_file(
    revision_id: uuid.UUID,
    request: Request,
    file: UploadFile = File(...),
    relative_path: str | None = Form(default=None),
    file_kind: str | None = Form(default=None),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    settings: Settings = Depends(get_settings),
) -> SourceFileResponse:
    rev = db.get(DesignRevision, revision_id)
    if rev is None:
        raise AppError(404, "REVISION_NOT_FOUND", "Design revision not found")
    project = db.get(Project, rev.project_id)
    if project is None:
        raise AppError(404, "PROJECT_NOT_FOUND", "Project not found")
    require_project_role(db, project, current_user.id, Role.ENGINEER)

    if rev.status == RevisionStatus.SEALED:
        raise AppError(
            409,
            "REVISION_IMMUTABLE",
            "Cannot upload files to a sealed design revision; create a new revision instead",
        )

    raw_name = relative_path or file.filename or ""
    normalized_path = validate_and_normalize_relative_path(raw_name)

    existing = db.execute(
        select(SourceFile).where(
            SourceFile.revision_id == rev.id,
            SourceFile.relative_path == normalized_path,
        )
    ).scalar_one_or_none()
    if existing is not None:
        raise AppError(
            409,
            "DUPLICATE_FILE_PATH",
            f"File '{normalized_path}' already exists in this revision",
        )

    # Read bounded bytes (max_upload_bytes + 1 to detect overflow safely)
    max_bytes = settings.max_upload_bytes
    chunks: list[bytes] = []
    total = 0
    while chunk := await file.read(65536):
        total += len(chunk)
        if total > max_bytes:
            raise AppError(
                413,
                "FILE_TOO_LARGE",
                f"Uploaded file exceeds maximum allowed size of {max_bytes} bytes",
            )
        chunks.append(chunk)
    data = b"".join(chunks)
    if len(data) == 0:
        raise AppError(400, "EMPTY_FILE", "Uploaded file must not be empty")

    kind = (file_kind or _infer_file_kind(normalized_path)).lower()
    if kind == "tb":
        kind = "testbench"
    if kind not in ALLOWED_FILE_KINDS:
        kind = "other"

    content_type = (file.content_type or "text/plain")[:128]
    file_id = uuid.uuid4()
    storage_key = build_source_storage_key(project.organization_id, project.id, rev.id, file_id)
    stored = get_storage().put_bytes(storage_key, data, content_type)

    sf = SourceFile(
        id=file_id,
        revision_id=rev.id,
        project_id=project.id,
        relative_path=normalized_path,
        file_kind=kind,
        content_type=content_type,
        size_bytes=stored.size_bytes,
        sha256_hash=stored.sha256_hash,
        storage_bucket=stored.bucket,
        storage_key=stored.key,
        uploaded_by=current_user.id,
    )
    db.add(sf)
    record_audit_log(
        db,
        action="file.upload",
        resource_type="source_file",
        resource_id=sf.id,
        organization_id=project.organization_id,
        actor_user_id=current_user.id,
        request=request,
        details={
            "relative_path": normalized_path,
            "size_bytes": stored.size_bytes,
            "sha256": stored.sha256_hash,
        },
    )
    db.commit()
    db.refresh(sf)
    return SourceFileResponse.model_validate(sf)


@router.get("/revisions/{revision_id}/files", response_model=PaginatedResponse[SourceFileResponse])
def list_revision_files(
    revision_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> PaginatedResponse[SourceFileResponse]:
    rev = db.get(DesignRevision, revision_id)
    if rev is None:
        raise AppError(404, "REVISION_NOT_FOUND", "Design revision not found")
    project = db.get(Project, rev.project_id)
    if project is None:
        raise AppError(404, "PROJECT_NOT_FOUND", "Project not found")
    require_project_role(db, project, current_user.id, Role.VIEWER)

    total = db.execute(
        select(func.count(SourceFile.id)).where(SourceFile.revision_id == rev.id)
    ).scalar_one()
    rows = (
        db.execute(
            select(SourceFile)
            .where(SourceFile.revision_id == rev.id)
            .order_by(SourceFile.relative_path.asc())
        )
        .scalars()
        .all()
    )
    return PaginatedResponse(
        items=[SourceFileResponse.model_validate(r) for r in rows],
        total=total,
        page=1,
        page_size=max(total, 1),
    )


@router.get("/files/{file_id}", response_model=SourceFileResponse)
def get_file_metadata(
    file_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> SourceFileResponse:
    sf = db.get(SourceFile, file_id)
    if sf is None:
        raise AppError(404, "FILE_NOT_FOUND", "Source file not found")
    project = db.get(Project, sf.project_id)
    if project is None:
        raise AppError(404, "PROJECT_NOT_FOUND", "Project not found")
    require_project_role(db, project, current_user.id, Role.VIEWER)
    return SourceFileResponse.model_validate(sf)


@router.get("/files/{file_id}/download")
def download_file(
    file_id: uuid.UUID,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> Response:
    sf = db.get(SourceFile, file_id)
    if sf is None:
        raise AppError(404, "FILE_NOT_FOUND", "Source file not found")
    project = db.get(Project, sf.project_id)
    if project is None:
        raise AppError(404, "PROJECT_NOT_FOUND", "Project not found")
    require_project_role(db, project, current_user.id, Role.VIEWER)

    data = get_storage().get_bytes(sf.storage_key)
    filename = sf.relative_path.split("/")[-1].replace('"', "")
    return Response(
        content=data,
        media_type=sf.content_type or "application/octet-stream",
        headers={
            "X-Content-SHA256": sf.sha256_hash,
            "Content-Disposition": f'attachment; filename="{filename}"',
        },
    )
