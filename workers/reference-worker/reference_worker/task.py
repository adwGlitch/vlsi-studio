"""Harmless predefined reference task executed by M1 cloud & self-hosted workers.

This module intentionally does NOT simulate Verilog or invoke any arbitrary shell
commands. It validates a sealed revision's manifest and staged source files,
calculates deterministic SHA-256 digests and structural file statistics, and
emits a JSON report artifact verifying the end-to-end execution pipeline.
"""

from __future__ import annotations

import json
import sys
import tempfile
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from vlsi_worker_common.security import (
    compute_bytes_sha256,
    compute_file_sha256,
    safe_join_within,
    validate_reference_task,
)


@dataclass(slots=True)
class ReferenceExecutionResult:
    success: bool
    summary: dict[str, Any]
    artifact_bytes: bytes | None = None
    artifact_name: str = "reference-report.json"
    artifact_sha256: str | None = None
    logs: list[str] = field(default_factory=list)
    error_message: str | None = None


def run_manifest_digest(
    *,
    job_id: str,
    revision_id: str,
    manifest: dict[str, Any],
    manifest_hash: str | None,
    staged_files: dict[str, bytes] | None = None,
    task_name: str | None = "manifest_digest",
    isolation_mode: str = "restricted_local",
    simulated_delay_seconds: float = 0.0,
) -> ReferenceExecutionResult:
    """Run the predefined ``manifest_digest`` task inside a disposable workspace."""
    logs: list[str] = []
    started_at = datetime.now(UTC)

    try:
        validated_task = validate_reference_task(task_name)
    except ValueError as exc:
        return ReferenceExecutionResult(
            success=False,
            summary={"task": task_name, "isolation_mode": isolation_mode},
            logs=[f"ERROR: {exc}"],
            error_message=str(exc),
        )

    logs.append(f"Starting predefined reference task '{validated_task}' for job {job_id}")
    logs.append(f"Execution isolation mode: {isolation_mode}")
    logs.append(f"Revision ID: {revision_id}")

    if simulated_delay_seconds > 0:
        bounded_delay = min(simulated_delay_seconds, 10.0)
        time.sleep(bounded_delay)

    staged = staged_files or {}
    file_entries: list[dict[str, Any]] = []
    total_bytes = 0
    total_lines = 0
    integrity_mismatches: list[str] = []

    manifest_files: dict[str, dict[str, Any]] = {}
    for item in manifest.get("files", []):
        if isinstance(item, dict) and isinstance(item.get("relative_path"), str):
            manifest_files[item["relative_path"]] = item

    with tempfile.TemporaryDirectory(prefix=f"vlsi-ref-{job_id[:8]}-") as tmp:
        workspace = Path(tmp)
        input_dir = workspace / "inputs"
        output_dir = workspace / "outputs"
        input_dir.mkdir(parents=True, exist_ok=True)
        output_dir.mkdir(parents=True, exist_ok=True)

        # Stage inputs strictly within input_dir
        for rel_path, content in sorted(staged.items()):
            target = safe_join_within(input_dir, rel_path)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)

            sha256 = compute_file_sha256(target)
            expected = manifest_files.get(rel_path, {}).get("sha256_hash")
            integrity_ok = expected is None or expected == sha256
            if not integrity_ok:
                integrity_mismatches.append(rel_path)

            line_count = content.count(b"\n") + (
                1 if content and not content.endswith(b"\n") else 0
            )
            total_bytes += len(content)
            total_lines += line_count
            file_entries.append(
                {
                    "relative_path": rel_path,
                    "size_bytes": len(content),
                    "line_count": line_count,
                    "sha256_hash": sha256,
                    "expected_sha256_hash": expected,
                    "integrity_verified": integrity_ok,
                }
            )
            logs.append(
                f"Verified input '{rel_path}' ({len(content)} bytes, sha256={sha256[:12]}...)"
            )

        if integrity_mismatches:
            msg = f"SHA-256 mismatch detected for staged files: {integrity_mismatches}"
            logs.append(f"ERROR: {msg}")
            return ReferenceExecutionResult(
                success=False,
                summary={
                    "task": validated_task,
                    "integrity_mismatches": integrity_mismatches,
                    "isolation_mode": isolation_mode,
                },
                logs=logs,
                error_message=msg,
            )

        finished_at = datetime.now(UTC)
        duration_ms = round((finished_at - started_at).total_seconds() * 1000, 2)
        report = {
            "schema_version": "0.1.0-m1",
            "job_id": job_id,
            "revision_id": revision_id,
            "manifest_hash": manifest_hash,
            "task": validated_task,
            "isolation_mode": isolation_mode,
            "python_version": (
                f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
            ),
            "started_at": started_at.isoformat(),
            "finished_at": finished_at.isoformat(),
            "duration_ms": duration_ms,
            "file_count": len(file_entries),
            "manifest_file_count": len(manifest_files),
            "total_bytes": total_bytes,
            "total_lines": total_lines,
            "files": file_entries,
            "note": (
                "M1 reference infrastructure task complete. No HDL simulation, synthesis, "
                "or physical implementation was performed."
            ),
        }
        artifact_bytes = json.dumps(report, indent=2, sort_keys=True).encode("utf-8")
        artifact_path = output_dir / "reference-report.json"
        artifact_path.write_bytes(artifact_bytes)
        artifact_sha256 = compute_bytes_sha256(artifact_bytes)

        logs.append(
            f"Generated reference-report.json ({len(artifact_bytes)} bytes, "
            f"sha256={artifact_sha256[:12]}...)"
        )
        logs.append(f"Completed reference task in {duration_ms} ms; cleaning workspace")

    return ReferenceExecutionResult(
        success=True,
        summary={
            "task": validated_task,
            "isolation_mode": isolation_mode,
            "file_count": len(file_entries),
            "manifest_file_count": len(manifest_files),
            "total_bytes": total_bytes,
            "total_lines": total_lines,
            "duration_ms": duration_ms,
            "artifact_sha256": artifact_sha256,
        },
        artifact_bytes=artifact_bytes,
        artifact_name="reference-report.json",
        artifact_sha256=artifact_sha256,
        logs=logs,
    )


def main() -> int:
    """Container entrypoint reading JSON payload from /workspace/input/job.json."""
    input_file = Path("/workspace/input/job.json")
    output_file = Path("/workspace/output/reference-report.json")
    if not input_file.is_file():
        print("Missing /workspace/input/job.json", file=sys.stderr)
        return 2

    payload = json.loads(input_file.read_text(encoding="utf-8"))
    files_dir = input_file.parent / "files"
    staged: dict[str, bytes] = {}
    if files_dir.is_dir():
        for path in sorted(files_dir.rglob("*")):
            if path.is_file():
                rel = path.relative_to(files_dir).as_posix()
                staged[rel] = path.read_bytes()

    result = run_manifest_digest(
        job_id=str(payload["job_id"]),
        revision_id=str(payload["revision_id"]),
        manifest=dict(payload.get("manifest") or {}),
        manifest_hash=payload.get("manifest_hash"),
        staged_files=staged,
        task_name=payload.get("task_name", "manifest_digest"),
        isolation_mode="docker",
    )
    for line in result.logs:
        print(line, flush=True)
    if not result.success or result.artifact_bytes is None:
        return 1
    output_file.parent.mkdir(parents=True, exist_ok=True)
    output_file.write_bytes(result.artifact_bytes)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
