"""Unit tests for the M1 reference task executor."""

from __future__ import annotations

from reference_worker.task import run_manifest_digest
from vlsi_worker_common.security import (
    compute_bytes_sha256,
    redact_sensitive_text,
    safe_join_within,
)


def test_manifest_digest_succeeds_with_matching_hashes() -> None:
    src = b"module top(input logic clk);\nendmodule\n"
    sha = compute_bytes_sha256(src)
    res = run_manifest_digest(
        job_id="11111111-1111-1111-1111-111111111111",
        revision_id="22222222-2222-2222-2222-222222222222",
        manifest={"files": [{"relative_path": "rtl/top.sv", "sha256_hash": sha}]},
        manifest_hash="abc123",
        staged_files={"rtl/top.sv": src},
    )
    assert res.success is True
    assert res.artifact_bytes is not None
    assert res.artifact_sha256 == compute_bytes_sha256(res.artifact_bytes)
    assert res.summary["file_count"] == 1
    assert res.summary["total_lines"] == 2


def test_manifest_digest_rejects_hash_mismatch() -> None:
    res = run_manifest_digest(
        job_id="11111111-1111-1111-1111-111111111111",
        revision_id="22222222-2222-2222-2222-222222222222",
        manifest={"files": [{"relative_path": "rtl/top.sv", "sha256_hash": "0" * 64}]},
        manifest_hash="abc123",
        staged_files={"rtl/top.sv": b"tampered"},
    )
    assert res.success is False
    assert "mismatch" in (res.error_message or "").lower()


def test_manifest_digest_rejects_disallowed_task() -> None:
    res = run_manifest_digest(
        job_id="11111111-1111-1111-1111-111111111111",
        revision_id="22222222-2222-2222-2222-222222222222",
        manifest={"files": []},
        manifest_hash="abc123",
        task_name="rm -rf /",
    )
    assert res.success is False
    assert "Unsupported reference task" in (res.error_message or "")


def test_security_helpers_block_traversal_and_redact_secrets(tmp_path) -> None:
    for bad in ("../escape.txt", "/etc/passwd", "a/../../b", "C:/Windows/win.ini", "bad\x00.v"):
        try:
            safe_join_within(tmp_path, bad)
            raise AssertionError(f"Should have rejected {bad!r}")
        except ValueError:
            pass
    redacted = redact_sensitive_text(
        'token=supersecret123 Authorization: Bearer abc.def.ghi {"password": "jsonpw"}'
    )
    assert "supersecret123" not in redacted
    assert "abc.def.ghi" not in redacted
    assert "jsonpw" not in redacted
