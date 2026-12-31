"""Durable best-effort object storage cleanup and replay backed by append-only audit logs."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

from sqlalchemy import not_, select
from sqlalchemy.orm import Session

from app.models import AuditLog, AuditStatus
from app.services.audit import record_audit_log
from app.services.storage import StorageBackend, get_storage

logger = logging.getLogger(__name__)

CLEANUP_PENDING_ACTION = "project.storage_cleanup_pending"
CLEANUP_COMPLETED_ACTION = "project.storage_cleanup_completed"
CLEANUP_FAILED_ACTION = "project.storage_cleanup_failed"
MAX_CLEANUP_ATTEMPTS = 10


def is_project_storage_key(
    key: str, organization_id: uuid.UUID | None, project_id: uuid.UUID
) -> bool:
    """Defense-in-depth check ensuring deletions only target keys owned by the project."""
    if organization_id is None:
        return False
    return key.startswith(f"orgs/{organization_id}/projects/{project_id}/")


def _extract_valid_key_list(raw: object) -> list[str] | None:
    if not isinstance(raw, list) or not raw:
        return None
    if not all(isinstance(item, str) and item for item in raw):
        return None
    return list(dict.fromkeys(raw))


def _utc_aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def delete_storage_keys(
    storage: StorageBackend, keys: Sequence[str]
) -> tuple[list[str], list[str]]:
    """Delete storage keys best-effort (deduplicated, preserving order)."""
    unique_keys = list(dict.fromkeys(keys))
    deleted_keys: list[str] = []
    failed_keys: list[str] = []
    for key in unique_keys:
        try:
            ok = storage.delete_object_checked(key)
        except Exception as exc:
            logger.warning(
                "Unexpected error deleting storage object key=%s (%s)",
                key,
                type(exc).__name__,
            )
            ok = False
        if ok:
            deleted_keys.append(key)
        else:
            failed_keys.append(key)
    return deleted_keys, failed_keys


def record_cleanup_result(
    db: Session,
    *,
    project_id: uuid.UUID,
    organization_id: uuid.UUID | None,
    cleanup_id: str,
    deleted_keys: list[str],
    failed_keys: list[str],
    actor_user_id: uuid.UUID | None = None,
) -> None:
    """Append the outcome of a project storage cleanup attempt to audit_logs."""
    if not failed_keys:
        record_audit_log(
            db,
            action=CLEANUP_COMPLETED_ACTION,
            resource_type="project",
            resource_id=str(project_id),
            organization_id=organization_id,
            actor_user_id=actor_user_id,
            status=AuditStatus.SUCCESS,
            details={
                "cleanup_id": cleanup_id,
                "deleted_count": len(deleted_keys),
            },
        )
    else:
        record_audit_log(
            db,
            action=CLEANUP_FAILED_ACTION,
            resource_type="project",
            resource_id=str(project_id),
            organization_id=organization_id,
            actor_user_id=actor_user_id,
            status=AuditStatus.FAILURE,
            details={
                "cleanup_id": cleanup_id,
                "deleted_count": len(deleted_keys),
                "failed_count": len(failed_keys),
                "failed_keys": list(failed_keys),
            },
        )


def replay_pending_storage_cleanups(
    db: Session,
    *,
    storage: StorageBackend | None = None,
    limit: int = 50,
    max_attempts: int = MAX_CLEANUP_ATTEMPTS,
    respect_backoff: bool = True,
) -> dict[str, int]:
    """Retry pending/failed project storage cleanups recorded in audit_logs (idempotent).

    Excludes completed cleanups via SQL, skips malformed failed_keys, intersects
    valid failure sets monotonically, bounds retries/backoff so permanently failing
    items cannot starve newer cleanups, and validates project key prefixes.
    Caller owns committing the session.
    """
    summary = {
        "cleanups_attempted": 0,
        "cleanups_completed": 0,
        "objects_deleted": 0,
        "objects_failed": 0,
    }
    if limit <= 0:
        return summary

    # Filter out completed cleanups directly in SQL before selecting pending candidates.
    completed_id_rows = (
        db.execute(
            select(AuditLog.details_json["cleanup_id"].as_string()).where(
                AuditLog.action == CLEANUP_COMPLETED_ACTION
            )
        )
        .scalars()
        .all()
    )
    completed_ids = {cid for cid in completed_id_rows if cid}

    pending_query = select(AuditLog).where(AuditLog.action == CLEANUP_PENDING_ACTION)
    if completed_ids:
        pending_query = pending_query.where(
            not_(AuditLog.details_json["cleanup_id"].as_string().in_(completed_ids))
        )
    pending_rows = (
        db.execute(pending_query.order_by(AuditLog.created_at.asc(), AuditLog.id.asc()))
        .scalars()
        .all()
    )
    if not pending_rows:
        return summary

    pending_by_id: dict[str, AuditLog] = {}
    project_ids: set[str] = set()
    for row in pending_rows:
        details = row.details_json if isinstance(row.details_json, dict) else {}
        cid = details.get("cleanup_id")
        if not isinstance(cid, str) or not cid or cid in pending_by_id:
            continue
        pending_by_id[cid] = row
        if row.resource_id is not None:
            project_ids.add(str(row.resource_id))

    if not pending_by_id:
        return summary

    # Load failed attempts only for the candidate project_ids (no full-table scan).
    failed_rows = (
        db.execute(
            select(AuditLog)
            .where(
                AuditLog.action == CLEANUP_FAILED_ACTION,
                AuditLog.resource_id.in_(project_ids),
            )
            .order_by(AuditLog.created_at.asc(), AuditLog.id.asc())
        )
        .scalars()
        .all()
    )

    attempt_counts: dict[str, int] = {}
    last_attempt_at: dict[str, datetime] = {}
    remaining_by_id: dict[str, set[str]] = {}
    for cid, prow in pending_by_id.items():
        pdetails = prow.details_json if isinstance(prow.details_json, dict) else {}
        valid_pending = _extract_valid_key_list(pdetails.get("pending_keys"))
        if valid_pending is not None:
            remaining_by_id[cid] = set(valid_pending)

    for frow in failed_rows:
        fdetails = frow.details_json if isinstance(frow.details_json, dict) else {}
        cid = fdetails.get("cleanup_id")
        if not isinstance(cid, str) or cid not in pending_by_id:
            continue
        attempt_counts[cid] = attempt_counts.get(cid, 0) + 1
        ts = _utc_aware(frow.created_at)
        if cid not in last_attempt_at or ts > last_attempt_at[cid]:
            last_attempt_at[cid] = ts
        # Ignore malformed/empty failed_keys so leaked blobs can never be silently closed.
        valid_failed = _extract_valid_key_list(fdetails.get("failed_keys"))
        if valid_failed is None:
            logger.warning(
                "Ignoring malformed failed_keys in %s for cleanup_id=%s",
                CLEANUP_FAILED_ACTION,
                cid,
            )
            continue
        if cid in remaining_by_id:
            remaining_by_id[cid] &= set(valid_failed)
        else:
            remaining_by_id[cid] = set(valid_failed)

    now = datetime.now(UTC)
    eligible: list[tuple[tuple[int, float, float], str, AuditLog]] = []
    for cid, prow in pending_by_id.items():
        attempts = attempt_counts.get(cid, 0)
        if attempts >= max_attempts:
            continue
        last_ts = last_attempt_at.get(cid)
        if respect_backoff and attempts > 0 and last_ts is not None:
            backoff_seconds = min(30 * (2 ** (attempts - 1)), 3600)
            if now < last_ts + timedelta(seconds=backoff_seconds):
                continue
        sort_key = (
            attempts,
            last_ts.timestamp() if last_ts is not None else 0.0,
            _utc_aware(prow.created_at).timestamp(),
        )
        eligible.append((sort_key, cid, prow))

    eligible.sort(key=lambda item: item[0])
    to_process = eligible[:limit]
    if not to_process:
        return summary

    active_storage = storage if storage is not None else get_storage()
    for _sort_key, cleanup_id, pending_row in to_process:
        try:
            project_id = uuid.UUID(str(pending_row.resource_id))
        except (TypeError, ValueError):
            logger.warning(
                "Skipping pending storage cleanup with invalid project_id=%s cleanup_id=%s",
                pending_row.resource_id,
                cleanup_id,
            )
            continue

        raw_keys = sorted(remaining_by_id.get(cleanup_id, set()))
        scoped_keys = [
            key
            for key in raw_keys
            if is_project_storage_key(key, pending_row.organization_id, project_id)
        ]
        if len(scoped_keys) != len(raw_keys):
            logger.warning(
                "Skipped %d out-of-prefix storage keys during cleanup replay "
                "project_id=%s cleanup_id=%s",
                len(raw_keys) - len(scoped_keys),
                project_id,
                cleanup_id,
            )

        deleted_keys, failed_keys = delete_storage_keys(active_storage, scoped_keys)
        record_cleanup_result(
            db,
            project_id=project_id,
            organization_id=pending_row.organization_id,
            cleanup_id=cleanup_id,
            deleted_keys=deleted_keys,
            failed_keys=failed_keys,
            actor_user_id=pending_row.actor_user_id,
        )
        summary["cleanups_attempted"] += 1
        summary["objects_deleted"] += len(deleted_keys)
        summary["objects_failed"] += len(failed_keys)
        if not failed_keys:
            summary["cleanups_completed"] += 1

    db.flush()
    return summary
