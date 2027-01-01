"""Executes claimed reference jobs cleanly and reports logs, artifacts, and final status."""

from __future__ import annotations

import logging
import threading
from typing import Any

import httpx

from agent.artifact_uploader import upload_artifact
from agent.config import AgentSettings
from agent.container_manager import ContainerManager
from agent.polling import download_job_file, post_job_event, update_job_status
from agent.security import build_auth_headers, ensure_allowed_task, sanitize_log_line
from reference_worker.task import run_manifest_digest
from vlsi_worker_common.security import normalize_relative_path

logger = logging.getLogger("vlsi.self_hosted_agent.executor")


def _compute_heartbeat_interval(timeout_seconds: int) -> float:
    return min(30.0, max(5.0, timeout_seconds / 4.0))


def _heartbeat_loop(
    stop_event: threading.Event,
    settings: AgentSettings,
    interval_seconds: float,
) -> None:
    """Keep worker heartbeat and job lease alive during long job execution."""
    while not stop_event.wait(interval_seconds):
        try:
            with httpx.Client(
                timeout=getattr(settings, "request_timeout_seconds", 15.0),
                verify=getattr(settings, "verify_tls", True),
            ) as hb_client:
                resp = hb_client.post(
                    f"{settings.api_base}/workers/heartbeat",
                    json={"status": "BUSY"},
                    headers=build_auth_headers(settings.worker_token),
                )
                resp.raise_for_status()
        except Exception as exc:
            logger.debug("Background job heartbeat failed: %s", type(exc).__name__)


def _stage_claimed_files(
    client: httpx.Client,
    settings: AgentSettings,
    job_id: str,
    files: list[dict[str, Any]],
    fencing_token: str | None,
) -> dict[str, bytes]:
    staged_files: dict[str, bytes] = {}
    for entry in files:
        raw_rel = entry.get("relative_path")
        if not isinstance(raw_rel, str):
            raise ValueError("Claimed file entry missing relative_path")
        norm_rel = normalize_relative_path(raw_rel)
        if norm_rel in staged_files:
            raise ValueError(f"Duplicate normalized staged path: '{norm_rel}'")
        content = download_job_file(
            client, settings, job_id, str(entry["id"]), fencing_token=fencing_token
        )
        staged_files[norm_rel] = content
    return staged_files


def execute_claimed_job(
    client: httpx.Client, settings: AgentSettings, claim_payload: dict[str, Any]
) -> dict[str, Any]:
    job = claim_payload["job"]
    job_id = str(job["id"])
    revision_id = str(job["revision_id"])
    manifest = dict(claim_payload.get("manifest_json") or {})
    manifest_hash = claim_payload.get("manifest_hash")
    files = list(claim_payload.get("files") or [])
    raw_fencing_token = claim_payload.get("fencing_token")
    fencing_token = raw_fencing_token if isinstance(raw_fencing_token, str) else None
    if not fencing_token:
        fencing_token = None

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
            fencing_token=fencing_token,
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
            fencing_token=fencing_token,
        )

    update_job_status(client, settings, job_id, status="RUNNING", fencing_token=fencing_token)

    timeout_seconds = int(job.get("timeout_seconds") or 120)
    heartbeat_interval = _compute_heartbeat_interval(timeout_seconds)
    stop_heartbeat = threading.Event()
    hb_thread = threading.Thread(
        target=_heartbeat_loop,
        args=(stop_heartbeat, settings, heartbeat_interval),
        daemon=True,
        name=f"vlsi-job-hb-{job_id[:8]}",
    )
    hb_thread.start()

    try:
        try:
            staged_files = _stage_claimed_files(client, settings, job_id, files, fencing_token)

            if settings.execution_mode == "docker":
                mgr = ContainerManager(
                    image=settings.reference_image,
                    timeout_seconds=timeout_seconds,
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
        finally:
            stop_heartbeat.set()
            hb_thread.join(timeout=2.0)
    except Exception as exc:
        err_msg = sanitize_log_line(f"{type(exc).__name__}: {exc}")[:250]
        try:
            post_job_event(
                client,
                settings,
                job_id,
                event_type="LOG",
                level="ERROR",
                message=err_msg,
                fencing_token=fencing_token,
            )
        except Exception as log_exc:
            logger.debug("Failed to post failure log: %s", type(log_exc).__name__)
        return update_job_status(
            client,
            settings,
            job_id,
            status="FAILED",
            error_code="REFERENCE_EXECUTION_FAILED",
            error_message=err_msg,
            fencing_token=fencing_token,
        )

    for line in result.logs:
        cleaned_line = sanitize_log_line(line)
        if not cleaned_line.strip():
            continue
        post_job_event(
            client,
            settings,
            job_id,
            event_type="LOG",
            level="ERROR" if line.startswith("ERROR:") else "INFO",
            message=cleaned_line,
            fencing_token=fencing_token,
        )

    if result.success and result.artifact_bytes is not None:
        upload_artifact(
            client,
            settings,
            job_id,
            filename=result.artifact_name,
            content=result.artifact_bytes,
            artifact_type="reference_report",
            fencing_token=fencing_token,
        )
        return update_job_status(
            client,
            settings,
            job_id,
            status="SUCCESS",
            result_json=result.summary,
            fencing_token=fencing_token,
        )

    final_error = sanitize_log_line(result.error_message or "Reference execution failed")[:250]
    return update_job_status(
        client,
        settings,
        job_id,
        status="FAILED",
        error_code="REFERENCE_EXECUTION_FAILED",
        error_message=final_error,
        result_json=result.summary,
        fencing_token=fencing_token,
    )
