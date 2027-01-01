"""Isolated Docker container manager with strict least-privilege runtime flags."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from reference_worker.task import ReferenceExecutionResult
from vlsi_worker_common.security import (
    compute_bytes_sha256,
    normalize_relative_path,
    safe_join_within,
)

MAX_ARTIFACT_BYTES = 10 * 1024 * 1024  # 10 MiB cap


def _chmod_tree_readable(root: Path) -> None:
    """Ensure non-root container user (uid 10001) can traverse/read staged inputs."""
    os.chmod(root, 0o755)  # noqa: S103  # disposable read-only input mount for uid 10001
    for dirpath, dirnames, filenames in os.walk(root):
        base = Path(dirpath)
        for d in dirnames:
            os.chmod(base / d, 0o755)  # noqa: S103
        for f in filenames:
            os.chmod(base / f, 0o644)


class ContainerManager:
    """Executes the allowlisted reference task image in a hardened container."""

    def __init__(self, image: str, timeout_seconds: int = 120) -> None:
        self.image = image
        self.timeout_seconds = timeout_seconds

    def run_reference_container(
        self,
        *,
        job_id: str,
        revision_id: str,
        manifest: dict[str, Any],
        manifest_hash: str | None,
        staged_files: dict[str, bytes],
        task_name: str,
    ) -> ReferenceExecutionResult:
        normalized_staged: dict[str, bytes] = {}
        for rel_path, data in staged_files.items():
            norm_path = normalize_relative_path(rel_path)
            if norm_path in normalized_staged:
                raise ValueError(f"Duplicate normalized staged path: '{norm_path}'")
            normalized_staged[norm_path] = data

        import docker  # imported lazily so environments without Docker stay testable

        client = docker.from_env()
        with tempfile.TemporaryDirectory(prefix=f"vlsi-agent-{job_id[:8]}-") as tmp:
            root = Path(tmp)
            in_dir = root / "input"
            out_dir = root / "output"
            files_dir = in_dir / "files"
            files_dir.mkdir(parents=True, exist_ok=True)
            out_dir.mkdir(parents=True, exist_ok=True)

            for norm_path, data in sorted(normalized_staged.items()):
                target = safe_join_within(files_dir, norm_path)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)

            (in_dir / "job.json").write_text(
                json.dumps(
                    {
                        "job_id": job_id,
                        "revision_id": revision_id,
                        "manifest": manifest,
                        "manifest_hash": manifest_hash,
                        "task_name": task_name,
                    }
                ),
                encoding="utf-8",
            )

            # Bind mounts mask image chown; explicitly grant traversal/write for uid 10001
            os.chmod(root, 0o755)  # noqa: S103  # scoped inside disposable tempdir
            _chmod_tree_readable(in_dir)
            os.chmod(out_dir, 0o777)  # noqa: S103  # scoped inside disposable tempdir

            container = client.containers.run(
                self.image,
                detach=True,
                user="10001:10001",
                network_mode="none",
                read_only=True,
                cap_drop=["ALL"],
                security_opt=["no-new-privileges:true"],
                pids_limit=64,
                mem_limit="256m",
                memswap_limit="256m",
                nano_cpus=500_000_000,
                volumes={
                    str(in_dir): {"bind": "/workspace/input", "mode": "ro"},
                    str(out_dir): {"bind": "/workspace/output", "mode": "rw"},
                },
                tmpfs={"/tmp": "rw,noexec,nosuid,size=32m"},  # noqa: S108
            )
            try:
                try:
                    wait_result = container.wait(timeout=self.timeout_seconds)
                    exit_code = int(wait_result.get("StatusCode", 1))
                except Exception as exc:
                    logs = (
                        container.logs(stdout=True, stderr=True)
                        .decode("utf-8", errors="replace")
                        .splitlines()
                    )
                    return ReferenceExecutionResult(
                        success=False,
                        summary={
                            "task": task_name,
                            "isolation_mode": "docker",
                            "timeout_seconds": self.timeout_seconds,
                        },
                        logs=logs,
                        error_message=(
                            f"Reference container wait failed/timed out: {type(exc).__name__}"
                        ),
                    )
                logs = (
                    container.logs(stdout=True, stderr=True)
                    .decode("utf-8", errors="replace")
                    .splitlines()
                )
            finally:
                container.remove(force=True)

            report_file = out_dir / "reference-report.json"
            if exit_code != 0 or not report_file.exists() or report_file.is_symlink():
                return ReferenceExecutionResult(
                    success=False,
                    summary={"task": task_name, "isolation_mode": "docker", "exit_code": exit_code},
                    logs=logs,
                    error_message=f"Reference container exited with status {exit_code}",
                )

            resolved = report_file.resolve()
            if not resolved.is_relative_to(out_dir.resolve()) or not resolved.is_file():
                return ReferenceExecutionResult(
                    success=False,
                    summary={"task": task_name, "isolation_mode": "docker", "exit_code": exit_code},
                    logs=logs,
                    error_message="Reference report path escaped output directory",
                )

            file_size = resolved.stat().st_size
            if file_size > MAX_ARTIFACT_BYTES:
                return ReferenceExecutionResult(
                    success=False,
                    summary={
                        "task": task_name,
                        "isolation_mode": "docker",
                        "size_bytes": file_size,
                    },
                    logs=logs,
                    error_message=f"Reference report exceeds {MAX_ARTIFACT_BYTES} byte limit",
                )

            artifact_bytes = resolved.read_bytes()
            sha = compute_bytes_sha256(artifact_bytes)
            summary = json.loads(artifact_bytes.decode("utf-8"))
            summary["artifact_sha256"] = sha
            return ReferenceExecutionResult(
                success=True,
                summary=summary,
                artifact_bytes=artifact_bytes,
                artifact_name="reference-report.json",
                artifact_sha256=sha,
                logs=logs,
            )
