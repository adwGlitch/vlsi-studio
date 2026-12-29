"""Isolated Docker container manager with strict least-privilege runtime flags."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any

from reference_worker.task import ReferenceExecutionResult
from vlsi_worker_common.security import compute_bytes_sha256, safe_join_within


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
        import docker  # imported lazily so environments without Docker stay testable

        client = docker.from_env()
        with tempfile.TemporaryDirectory(prefix=f"vlsi-agent-{job_id[:8]}-") as tmp:
            root = Path(tmp)
            in_dir = root / "input"
            out_dir = root / "output"
            files_dir = in_dir / "files"
            files_dir.mkdir(parents=True, exist_ok=True)
            out_dir.mkdir(parents=True, exist_ok=True)

            for rel_path, data in sorted(staged_files.items()):
                target = safe_join_within(files_dir, rel_path)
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

            container = client.containers.run(
                self.image,
                detach=True,
                network_mode="none",
                read_only=True,
                cap_drop=["ALL"],
                security_opt=["no-new-privileges:true"],
                pids_limit=64,
                mem_limit="256m",
                nano_cpus=500_000_000,
                volumes={
                    str(in_dir): {"bind": "/workspace/input", "mode": "ro"},
                    str(out_dir): {"bind": "/workspace/output", "mode": "rw"},
                },
                tmpfs={"/tmp": "rw,noexec,nosuid,size=32m"},  # noqa: S108
            )
            try:
                wait_result = container.wait(timeout=self.timeout_seconds)
                exit_code = int(wait_result.get("StatusCode", 1))
                logs = (
                    container.logs(stdout=True, stderr=True)
                    .decode("utf-8", errors="replace")
                    .splitlines()
                )
            finally:
                container.remove(force=True)

            report_file = out_dir / "reference-report.json"
            if exit_code != 0 or not report_file.is_file():
                return ReferenceExecutionResult(
                    success=False,
                    summary={"task": task_name, "isolation_mode": "docker", "exit_code": exit_code},
                    logs=logs,
                    error_message=f"Reference container exited with status {exit_code}",
                )

            artifact_bytes = report_file.read_bytes()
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
