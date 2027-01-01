"""Harmless predefined reference task executed by M1 cloud & self-hosted workers.

This module intentionally does NOT simulate Verilog or invoke any arbitrary shell
commands. It validates a sealed revision's manifest and staged source files,
calculates deterministic SHA-256 digests and structural file statistics, and
emits a JSON report artifact verifying the end-to-end execution pipeline.
"""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from vlsi_worker_common.security import (
    compute_bytes_sha256,
    compute_file_sha256,
    normalize_relative_path,
    safe_join_within,
    validate_reference_task,
)

_SHA256_HEX_RE = re.compile(r"^[0-9a-fA-F]{64}$")


@dataclass(slots=True)
class ReferenceExecutionResult:
    success: bool
    summary: dict[str, Any]
    artifact_bytes: bytes | None = None
    artifact_name: str = "reference-report.json"
    artifact_sha256: str | None = None
    logs: list[str] = field(default_factory=list)
    error_message: str | None = None


def _manifest_failure(
    *,
    task: str,
    isolation_mode: str,
    logs: list[str],
    error_message: str,
    extra_summary: dict[str, Any] | None = None,
) -> ReferenceExecutionResult:
    logs.append(f"ERROR: {error_message}")
    summary: dict[str, Any] = {"task": task, "isolation_mode": isolation_mode}
    if extra_summary:
        summary.update(extra_summary)
    return ReferenceExecutionResult(
        success=False,
        summary=summary,
        artifact_bytes=None,
        logs=logs,
        error_message=error_message,
    )


def _validate_manifest_entries(manifest: dict[str, Any]) -> dict[str, str]:
    """Validate manifest structure and return normalized relative_path -> lowercase sha256."""
    if not isinstance(manifest, dict):
        raise ValueError("Invalid manifest: expected a JSON object")

    raw_files = manifest.get("files")
    if not isinstance(raw_files, list):
        raise ValueError("Invalid manifest: 'files' must be a list")

    if "file_count" in manifest and manifest["file_count"] is not None:
        declared_count = manifest["file_count"]
        if (
            not isinstance(declared_count, int)
            or isinstance(declared_count, bool)
            or declared_count != len(raw_files)
        ):
            raise ValueError("Invalid manifest: 'file_count' does not match 'files' length")

    expected_map: dict[str, str] = {}
    for idx, item in enumerate(raw_files):
        if not isinstance(item, dict):
            raise ValueError(f"Invalid manifest entry at index {idx}: expected object")
        raw_rel = item.get("relative_path")
        if not isinstance(raw_rel, str):
            raise ValueError(
                f"Invalid manifest entry at index {idx}: 'relative_path' must be a string"
            )
        try:
            norm_rel = normalize_relative_path(raw_rel)
        except ValueError as exc:
            raise ValueError(f"Invalid manifest path at index {idx}: {exc}") from exc

        if norm_rel in expected_map:
            raise ValueError(f"Duplicate normalized manifest path: '{norm_rel}'")

        raw_hash = item.get("sha256_hash")
        if not isinstance(raw_hash, str) or not _SHA256_HEX_RE.fullmatch(raw_hash):
            raise ValueError(f"Invalid or missing sha256_hash for manifest entry '{norm_rel}'")
        expected_map[norm_rel] = raw_hash.lower()

    return expected_map


def _validate_staged_files(staged_files: dict[str, bytes] | None) -> dict[str, bytes]:
    """Validate and normalize staged file mapping, rejecting duplicates and invalid paths."""
    raw_staged: Any = {} if staged_files is None else staged_files
    if not isinstance(raw_staged, Mapping):
        raise ValueError("Invalid staged_files: expected a mapping of path to bytes")

    normalized_staged: dict[str, bytes] = {}
    for raw_key, content in raw_staged.items():
        if not isinstance(raw_key, str):
            raise ValueError("Invalid staged file path: key must be a string")
        try:
            norm_key = normalize_relative_path(raw_key)
        except ValueError as exc:
            raise ValueError(f"Invalid staged file path: {exc}") from exc

        if norm_key in normalized_staged:
            raise ValueError(f"Duplicate normalized staged path: '{norm_key}'")
        if not isinstance(content, bytes):
            raise ValueError(f"Invalid staged file content for '{norm_key}': expected bytes")
        normalized_staged[norm_key] = content

    return normalized_staged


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
            artifact_bytes=None,
            logs=[f"ERROR: {exc}"],
            error_message=str(exc),
        )

    logs.append(f"Starting predefined reference task '{validated_task}' for job {job_id}")
    logs.append(f"Execution isolation mode: {isolation_mode}")
    logs.append(f"Revision ID: {revision_id}")

    if simulated_delay_seconds > 0:
        bounded_delay = min(simulated_delay_seconds, 10.0)
        time.sleep(bounded_delay)

    try:
        expected_map = _validate_manifest_entries(manifest)
        normalized_staged = _validate_staged_files(staged_files)
    except ValueError as exc:
        return _manifest_failure(
            task=validated_task,
            isolation_mode=isolation_mode,
            logs=logs,
            error_message=str(exc),
        )

    expected_paths = set(expected_map.keys())
    staged_paths = set(normalized_staged.keys())
    missing_files = sorted(expected_paths - staged_paths)
    extra_files = sorted(staged_paths - expected_paths)
    if missing_files or extra_files:
        mismatch_parts: list[str] = []
        if missing_files:
            mismatch_parts.append(f"missing_files={missing_files}")
        if extra_files:
            mismatch_parts.append(f"extra_files={extra_files}")
        return _manifest_failure(
            task=validated_task,
            isolation_mode=isolation_mode,
            logs=logs,
            error_message=(
                "Staged files do not match sealed manifest (" + "; ".join(mismatch_parts) + ")"
            ),
            extra_summary={
                "missing_files": missing_files,
                "extra_files": extra_files,
                "file_count": len(staged_paths),
                "manifest_file_count": len(expected_paths),
            },
        )

    file_entries: list[dict[str, Any]] = []
    total_bytes = 0
    total_lines = 0
    integrity_mismatches: list[str] = []

    with tempfile.TemporaryDirectory(prefix=f"vlsi-ref-{job_id[:8]}-") as tmp:
        workspace = Path(tmp)
        input_dir = workspace / "inputs"
        output_dir = workspace / "outputs"
        input_dir.mkdir(parents=True, exist_ok=True)
        output_dir.mkdir(parents=True, exist_ok=True)

        if not expected_paths and not staged_paths:
            logs.append("Verified empty sealed manifest (0 expected files, 0 staged files)")

        # Stage inputs strictly within input_dir and verify SHA-256 digests
        for norm_path, content in sorted(normalized_staged.items()):
            try:
                target = safe_join_within(input_dir, norm_path)
            except ValueError as exc:
                return _manifest_failure(
                    task=validated_task,
                    isolation_mode=isolation_mode,
                    logs=logs,
                    error_message=f"Staged path failed security validation '{norm_path}': {exc}",
                )

            target.parent.mkdir(parents=True, exist_ok=True)
            if target.is_symlink():
                return _manifest_failure(
                    task=validated_task,
                    isolation_mode=isolation_mode,
                    logs=logs,
                    error_message=f"Symlinks are not permitted in staged workspace: '{norm_path}'",
                )
            target.write_bytes(content)
            if target.is_symlink():
                return _manifest_failure(
                    task=validated_task,
                    isolation_mode=isolation_mode,
                    logs=logs,
                    error_message=f"Symlinks are not permitted in staged workspace: '{norm_path}'",
                )

            sha256 = compute_file_sha256(target).lower()
            expected_sha256 = expected_map[norm_path]
            integrity_ok = sha256 == expected_sha256
            if not integrity_ok:
                integrity_mismatches.append(norm_path)

            line_count = content.count(b"\n") + (
                1 if content and not content.endswith(b"\n") else 0
            )
            total_bytes += len(content)
            total_lines += line_count
            file_entries.append(
                {
                    "relative_path": norm_path,
                    "size_bytes": len(content),
                    "line_count": line_count,
                    "sha256_hash": sha256,
                    "expected_sha256_hash": expected_sha256,
                    "integrity_verified": integrity_ok,
                }
            )
            logs.append(
                f"Verified input '{norm_path}' ({len(content)} bytes, sha256={sha256[:12]}...)"
            )

        if integrity_mismatches:
            msg = f"SHA-256 mismatch detected for staged files: {integrity_mismatches}"
            return _manifest_failure(
                task=validated_task,
                isolation_mode=isolation_mode,
                logs=logs,
                error_message=msg,
                extra_summary={
                    "integrity_mismatches": integrity_mismatches,
                    "file_count": len(file_entries),
                    "manifest_file_count": len(expected_map),
                },
            )

        if len(file_entries) != len(expected_map):
            return _manifest_failure(
                task=validated_task,
                isolation_mode=isolation_mode,
                logs=logs,
                error_message=(
                    f"Verified file count ({len(file_entries)}) does not match manifest "
                    f"({len(expected_map)})"
                ),
                extra_summary={
                    "file_count": len(file_entries),
                    "manifest_file_count": len(expected_map),
                },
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
            "manifest_file_count": len(expected_map),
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
            "manifest_file_count": len(expected_map),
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


def _collect_staged_workspace_files(files_dir: Path) -> dict[str, bytes]:
    """Walk ``files_dir`` without following symlinks and collect validated relative file bytes."""
    staged: dict[str, bytes] = {}
    if not (files_dir.is_symlink() or files_dir.exists()):
        return staged

    if files_dir.is_symlink() or not files_dir.is_dir():
        raise ValueError("staged files root is invalid or a symlink")

    files_root_resolved = files_dir.resolve()
    for dirpath, dirnames, filenames in os.walk(files_dir, followlinks=False):
        cur_dir = Path(dirpath)
        if cur_dir.is_symlink() or not cur_dir.resolve().is_relative_to(files_root_resolved):
            raise ValueError("symlink or escaping directory detected")

        dirnames.sort()
        for dname in dirnames:
            dpath = cur_dir / dname
            if dpath.is_symlink() or not dpath.resolve().is_relative_to(files_root_resolved):
                raise ValueError("symlink directory detected")

        for fname in sorted(filenames):
            fpath = cur_dir / fname
            if (
                fpath.is_symlink()
                or not fpath.resolve().is_relative_to(files_root_resolved)
                or not fpath.is_file()
            ):
                raise ValueError("symlink or escaping file detected")

            raw_rel = fpath.relative_to(files_dir).as_posix()
            norm_rel = normalize_relative_path(raw_rel)
            if norm_rel in staged:
                raise ValueError(f"duplicate normalized path '{norm_rel}'")
            staged[norm_rel] = fpath.read_bytes()

    return staged


def main(
    input_file: Path = Path("/workspace/input/job.json"),
    output_file: Path = Path("/workspace/output/reference-report.json"),
) -> int:
    """Container entrypoint reading JSON payload from ``input_file``."""
    if input_file.is_symlink():
        print(
            "ERROR: Staged workspace failed security validation: job manifest cannot be a symlink",
            flush=True,
        )
        return 1
    if not input_file.is_file():
        print("Missing input job.json", file=sys.stderr)
        return 2

    try:
        payload = json.loads(input_file.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        print(
            "ERROR: Staged workspace failed security validation: "
            f"invalid job JSON ({type(exc).__name__})",
            flush=True,
        )
        return 1

    if not isinstance(payload, dict) or "job_id" not in payload or "revision_id" not in payload:
        print(
            "ERROR: Staged workspace failed security validation: invalid job payload structure",
            flush=True,
        )
        return 1

    files_dir = input_file.parent / "files"
    try:
        staged = _collect_staged_workspace_files(files_dir)
    except ValueError as exc:
        print(f"ERROR: Staged workspace failed security validation: {exc}", flush=True)
        return 1

    raw_manifest = payload.get("manifest")
    if raw_manifest is None:
        manifest: dict[str, Any] = {}
    elif isinstance(raw_manifest, dict):
        manifest = raw_manifest
    else:
        print("ERROR: Invalid manifest: expected a JSON object", flush=True)
        return 1

    result = run_manifest_digest(
        job_id=str(payload["job_id"]),
        revision_id=str(payload["revision_id"]),
        manifest=manifest,
        manifest_hash=payload.get("manifest_hash"),
        staged_files=staged,
        task_name=payload.get("task_name", "manifest_digest"),
        isolation_mode="docker",
    )
    for line in result.logs:
        print(line, flush=True)
    if not result.success or result.artifact_bytes is None:
        return 1
    if output_file.is_symlink():
        print(
            "ERROR: Staged workspace failed security validation: output path cannot be a symlink",
            flush=True,
        )
        return 1
    output_file.parent.mkdir(parents=True, exist_ok=True)
    output_file.write_bytes(result.artifact_bytes)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
