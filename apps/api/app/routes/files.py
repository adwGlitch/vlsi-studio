"""Source file upload, metadata listing, and verified download endpoints."""

from __future__ import annotations

import logging
import uuid

from fastapi import APIRouter, Depends, File, Form, Request, Response, UploadFile, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.database import get_db
from app.dependencies import get_current_user, require_csrf_header
from app.errors import AppError
from app.logging import log_event
from app.models import DesignRevision, Project, RevisionStatus, Role, SourceFile, User
from app.schemas.contracts import PaginatedResponse, SourceFileResponse
from app.security.rbac import require_project_role
from app.services.audit import record_audit_log
from app.services.storage import (
    StorageBackend,
    build_source_storage_key,
    delete_object_offloop,
    get_storage,
    put_bytes_offloop,
    run_storage_call,
    validate_and_normalize_relative_path,
)

logger = logging.getLogger(__name__)
router = APIRouter(tags=["files"])


def _is_duplicate_source_file_error(exc: IntegrityError) -> bool:
    """Return True only for violations of uq_source_file_rev_path."""
    orig = exc.orig
    pgcode = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
    diag = getattr(orig, "diag", None)
    constraint = getattr(diag, "constraint_name", None)
    if pgcode == "23505":
        return constraint == "uq_source_file_rev_path" or "uq_source_file_rev_path" in str(orig)
    text = str(orig)
    return "UNIQUE constraint failed: source_files.revision_id, source_files.relative_path" in text


def _safe_delete_object(storage: StorageBackend, key: str) -> None:
    """Best-effort cleanup of an orphaned blob without masking the triggering error."""
    try:
        storage.delete_object(key)
    except Exception as exc:
        log_event(
            logger,
            logging.WARNING,
            "Failed to clean up orphaned storage object",
            storage_key=key,
            error_type=type(exc).__name__,
        )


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
        select(SourceFile.id).where(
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

    # Capture scalar identifiers and end the read-only transaction before slow
    # file/storage I/O so no idle-in-transaction snapshot remains open.
    rev_id = rev.id
    project_id = project.id
    org_id = project.organization_id
    user_id = current_user.id
    db.rollback()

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
    chunks.clear()
    if len(data) == 0:
        raise AppError(400, "EMPTY_FILE", "Uploaded file must not be empty")

    kind = (file_kind or _infer_file_kind(normalized_path)).lower()
    if kind == "tb":
        kind = "testbench"
    if kind not in ALLOWED_FILE_KINDS:
        kind = "other"

    content_type = (file.content_type or "text/plain")[:128]
    file_id = uuid.uuid4()
    storage_key = build_source_storage_key(org_id, project_id, rev_id, file_id)
    storage = await run_storage_call(get_storage)
    stored = await put_bytes_offloop(
        storage, storage_key, data, content_type, cleanup_fn=_safe_delete_object
    )

    # Critical section: lock parent project FOR SHARE then design_revisions FOR UPDATE
    # (consistent parent->child order with delete_project and seal_revision to prevent AB-BA
    # deadlocks) before rechecking status/duplicates and inserting.
    committed = False
    try:
        locked_project = db.execute(
            select(Project)
            .where(Project.id == project_id)
            .with_for_update(read=True)
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()
        if locked_project is None:
            raise AppError(404, "PROJECT_NOT_FOUND", "Project not found")
        require_project_role(db, locked_project, user_id, Role.ENGINEER)
        locked_rev = db.execute(
            select(DesignRevision)
            .where(DesignRevision.id == rev_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()
        if locked_rev is None:
            raise AppError(404, "REVISION_NOT_FOUND", "Design revision not found")
        if locked_rev.project_id != locked_project.id:
            raise AppError(
                409,
                "REVISION_PROJECT_MISMATCH",
                "Design revision does not belong to this project",
            )
        if locked_rev.status == RevisionStatus.SEALED:
            raise AppError(
                409,
                "REVISION_IMMUTABLE",
                "Cannot upload files to a sealed design revision; create a new revision instead",
            )

        duplicate = db.execute(
            select(SourceFile.id).where(
                SourceFile.revision_id == rev_id,
                SourceFile.relative_path == normalized_path,
            )
        ).scalar_one_or_none()
        if duplicate is not None:
            raise AppError(
                409,
                "DUPLICATE_FILE_PATH",
                f"File '{normalized_path}' already exists in this revision",
            )

        sf = SourceFile(
            id=file_id,
            revision_id=rev_id,
            project_id=locked_project.id,
            relative_path=normalized_path,
            file_kind=kind,
            content_type=content_type,
            size_bytes=stored.size_bytes,
            sha256_hash=stored.sha256_hash,
            storage_bucket=stored.bucket,
            storage_key=stored.key,
            uploaded_by=user_id,
        )
        db.add(sf)
        record_audit_log(
            db,
            action="file.upload",
            resource_type="source_file",
            resource_id=sf.id,
            organization_id=locked_project.organization_id,
            actor_user_id=user_id,
            request=request,
            details={
                "relative_path": normalized_path,
                "size_bytes": stored.size_bytes,
                "sha256": stored.sha256_hash,
            },
        )
        db.commit()
        committed = True
    except AppError:
        try:
            db.rollback()
        finally:
            if not committed:
                await delete_object_offloop(storage, stored.key, cleanup_fn=_safe_delete_object)
        raise
    except IntegrityError as exc:
        try:
            db.rollback()
        finally:
            if not committed:
                await delete_object_offloop(storage, stored.key, cleanup_fn=_safe_delete_object)
        if _is_duplicate_source_file_error(exc):
            raise AppError(
                409,
                "DUPLICATE_FILE_PATH",
                f"File '{normalized_path}' already exists in this revision",
            ) from exc
        raise
    except BaseException:
        try:
            db.rollback()
        finally:
            if not committed:
                await delete_object_offloop(storage, stored.key, cleanup_fn=_safe_delete_object)
        raise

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
