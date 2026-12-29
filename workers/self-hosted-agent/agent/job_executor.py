"""Executes claimed reference jobs cleanly and reports logs, artifacts, and final status."""

from __future__ import annotations

from typing import Any

import httpx

from agent.artifact_uploader import upload_artifact
from agent.config import AgentSettings
from agent.container_manager import ContainerManager
from agent.polling import download_job_file, post_job_event, update_job_status
from agent.security import ensure_allowed_task, sanitize_log_line
from reference_worker.task import run_manifest_digest


def execute_claimed_job(
    client: httpx.Client, settings: AgentSettings, claim_payload: dict[str, Any]
) -> dict[str, Any]:
    job = claim_payload["job"]
    job_id = str(job["id"])
    revision_id = str(job["revision_id"])
    manifest = dict(claim_payload.get("manifest_json") or {})
    manifest_hash = claim_payload.get("manifest_hash")
    files = list(claim_payload.get("files") or [])

    if job.get("job_type") != "REFERENCE":
        return update_job_status(
            client,
            settings,
            job_id,
            status="FAILED",
            error_code="UNSUPPORTED_JOB_TYPE",
            error_message=(
                f"Self-hosted agent M1 supports only REFERENCE jobs, got {job.get('job_type')}"
            ),
        )

    try:
        task_name = ensure_allowed_task((job.get("config_json") or {}).get("task_name"))
    except ValueError as exc:
        return update_job_status(
            client,
            settings,
            job_id,
            status="FAILED",
            error_code="DISALLOWED_TASK",
            error_message=str(exc),
        )

    update_job_status(client, settings, job_id, status="RUNNING")

    staged_files: dict[str, bytes] = {}
    for entry in files:
        content = download_job_file(client, settings, job_id, str(entry["id"]))
        staged_files[str(entry["relative_path"])] = content

    if settings.execution_mode == "docker":
        mgr = ContainerManager(
            image=settings.reference_image,
            timeout_seconds=int(job.get("timeout_seconds") or 120),
        )
        result = mgr.run_reference_container(
            job_id=job_id,
            revision_id=revision_id,
            manifest=manifest,
            manifest_hash=manifest_hash,
            staged_files=staged_files,
            task_name=task_name,
        )
    else:
        result = run_manifest_digest(
            job_id=job_id,
            revision_id=revision_id,
            manifest=manifest,
            manifest_hash=manifest_hash,
            staged_files=staged_files,
            task_name=task_name,
            isolation_mode="restricted_local",
        )

    for line in result.logs:
        post_job_event(
            client,
            settings,
            job_id,
            event_type="LOG",
            level="ERROR" if line.startswith("ERROR:") else "INFO",
            message=sanitize_log_line(line),
        )

    if result.success and result.artifact_bytes is not None:
        upload_artifact(
            client,
            settings,
            job_id,
            filename=result.artifact_name,
            content=result.artifact_bytes,
            artifact_type="reference_report",
        )
        return update_job_status(
            client,
            settings,
            job_id,
            status="SUCCESS",
            result_json=result.summary,
        )

    return update_job_status(
        client,
        settings,
        job_id,
        status="FAILED",
        error_code="REFERENCE_EXECUTION_FAILED",
        error_message=result.error_message or "Reference execution failed",
        result_json=result.summary,
    )
