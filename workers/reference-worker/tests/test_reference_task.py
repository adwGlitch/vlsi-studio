"""Unit tests for the M1 reference task executor."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any

import pytest

from reference_worker.task import main, run_manifest_digest
from vlsi_worker_common.security import (
    compute_bytes_sha256,
    normalize_relative_path,
    redact_sensitive_text,
    safe_join_within,
)

JOB_ID = "11111111-1111-1111-1111-111111111111"
REV_ID = "22222222-2222-2222-2222-222222222222"


def _make_symlink_or_patch(
    monkeypatch: pytest.MonkeyPatch,
    link_path: Path,
    target_path: Path,
    *,
    is_dir: bool,
) -> None:
    """Create an OS symlink, or simulate symlink metadata on unprivileged Windows hosts."""
    try:
        link_path.symlink_to(target_path, target_is_directory=is_dir)
    except OSError:
        if is_dir:
            link_path.mkdir(parents=True, exist_ok=True)
        else:
            link_path.parent.mkdir(parents=True, exist_ok=True)
            link_path.write_bytes(b"placeholder")

        orig_is_symlink = Path.is_symlink
        orig_resolve = Path.resolve
        link_str = str(link_path)
        target_resolved = target_path.resolve()

        def fake_is_symlink(self: Path) -> bool:
            if str(self) == link_str:
                return True
            return orig_is_symlink(self)

        def fake_resolve(self: Path, strict: bool = False) -> Path:
            if str(self) == link_str:
                return target_resolved
            return orig_resolve(self, strict=strict)

        monkeypatch.setattr(Path, "is_symlink", fake_is_symlink)
        monkeypatch.setattr(Path, "resolve", fake_resolve)


def test_manifest_digest_succeeds_with_matching_hashes() -> None:
    src = b"module top(input logic clk);\nendmodule\n"
    sha = compute_bytes_sha256(src)
    res = run_manifest_digest(
        job_id=JOB_ID,
        revision_id=REV_ID,
        manifest={
            "file_count": 1,
            "files": [{"relative_path": "rtl/top.sv", "sha256_hash": sha.upper()}],
        },
        manifest_hash="abc123",
        staged_files={"rtl/top.sv": src},
    )
    assert res.success is True
    assert res.artifact_bytes is not None
    assert res.artifact_sha256 == compute_bytes_sha256(res.artifact_bytes)
    assert res.summary["file_count"] == 1
    assert res.summary["manifest_file_count"] == 1
    assert res.summary["total_lines"] == 2


def test_manifest_digest_rejects_missing_files() -> None:
    src = b"module top;\nendmodule\n"
    sha = compute_bytes_sha256(src)
    res = run_manifest_digest(
        job_id=JOB_ID,
        revision_id=REV_ID,
        manifest={
            "file_count": 2,
            "files": [
                {"relative_path": "rtl/top.sv", "sha256_hash": sha},
                {"relative_path": "rtl/sub.sv", "sha256_hash": sha},
            ],
        },
        manifest_hash="abc123",
        staged_files={"rtl/top.sv": src},
    )
    assert res.success is False
    assert res.artifact_bytes is None
    assert res.summary["missing_files"] == ["rtl/sub.sv"]
    assert res.summary["extra_files"] == []


def test_manifest_digest_rejects_extra_files() -> None:
    src = b"module top;\nendmodule\n"
    sha = compute_bytes_sha256(src)
    res = run_manifest_digest(
        job_id=JOB_ID,
        revision_id=REV_ID,
        manifest={
            "file_count": 1,
            "files": [{"relative_path": "rtl/top.sv", "sha256_hash": sha}],
        },
        manifest_hash="abc123",
        staged_files={"rtl/top.sv": src, "rtl/unlisted.sv": b"extra"},
    )
    assert res.success is False
    assert res.artifact_bytes is None
    assert res.summary["missing_files"] == []
    assert res.summary["extra_files"] == ["rtl/unlisted.sv"]


def test_manifest_digest_rejects_duplicate_normalized_paths() -> None:
    src = b"module a;\nendmodule\n"
    sha = compute_bytes_sha256(src)

    dup_staged = run_manifest_digest(
        job_id=JOB_ID,
        revision_id=REV_ID,
        manifest={"files": [{"relative_path": "rtl/a.v", "sha256_hash": sha}]},
        manifest_hash="abc123",
        staged_files={"rtl/a.v": src, "rtl//a.v": src},
    )
    assert dup_staged.success is False
    assert dup_staged.artifact_bytes is None

    dup_staged_backslash = run_manifest_digest(
        job_id=JOB_ID,
        revision_id=REV_ID,
        manifest={"files": [{"relative_path": "rtl/a.v", "sha256_hash": sha}]},
        manifest_hash="abc123",
        staged_files={"rtl/a.v": src, "rtl\\a.v": src},
    )
    assert dup_staged_backslash.success is False
    assert dup_staged_backslash.artifact_bytes is None

    dup_manifest = run_manifest_digest(
        job_id=JOB_ID,
        revision_id=REV_ID,
        manifest={
            "files": [
                {"relative_path": "rtl/a.v", "sha256_hash": sha},
                {"relative_path": "rtl//a.v", "sha256_hash": sha},
            ]
        },
        manifest_hash="abc123",
        staged_files={"rtl/a.v": src},
    )
    assert dup_manifest.success is False
    assert dup_manifest.artifact_bytes is None

    dup_manifest_backslash = run_manifest_digest(
        job_id=JOB_ID,
        revision_id=REV_ID,
        manifest={
            "files": [
                {"relative_path": "rtl/a.v", "sha256_hash": sha},
                {"relative_path": "rtl\\a.v", "sha256_hash": sha},
            ]
        },
        manifest_hash="abc123",
        staged_files={"rtl/a.v": src},
    )
    assert dup_manifest_backslash.success is False
    assert dup_manifest_backslash.artifact_bytes is None


def test_manifest_digest_rejects_hash_mismatch_and_invalid_hashes() -> None:
    res = run_manifest_digest(
        job_id=JOB_ID,
        revision_id=REV_ID,
        manifest={"files": [{"relative_path": "rtl/top.sv", "sha256_hash": "0" * 64}]},
        manifest_hash="abc123",
        staged_files={"rtl/top.sv": b"tampered"},
    )
    assert res.success is False
    assert res.artifact_bytes is None
    assert "mismatch" in (res.error_message or "").lower()

    for bad_entry in (
        {"relative_path": "rtl/top.sv"},
        {"relative_path": "rtl/top.sv", "sha256_hash": None},
        {"relative_path": "rtl/top.sv", "sha256_hash": ""},
        {"relative_path": "rtl/top.sv", "sha256_hash": "deadbeef"},
        {"relative_path": "rtl/top.sv", "sha256_hash": "z" * 64},
    ):
        bad_res = run_manifest_digest(
            job_id=JOB_ID,
            revision_id=REV_ID,
            manifest={"files": [bad_entry]},
            manifest_hash="abc123",
            staged_files={"rtl/top.sv": b"module top; endmodule\n"},
        )
        assert bad_res.success is False
        assert bad_res.artifact_bytes is None


def test_manifest_digest_rejects_traversal_and_hides_temp_paths() -> None:
    src = b"module bad; endmodule\n"
    sha = compute_bytes_sha256(src)
    temp_root = str(Path(tempfile.gettempdir()).resolve())

    for bad_path in (
        "../evil.v",
        "/etc/passwd",
        "C:/foo.v",
        "rtl\x00.v",
        "rtl/\nevil.v",
    ):
        res = run_manifest_digest(
            job_id=JOB_ID,
            revision_id=REV_ID,
            manifest={"files": [{"relative_path": "rtl/ok.v", "sha256_hash": sha}]},
            manifest_hash="abc123",
            staged_files={bad_path: src},
        )
        assert res.success is False
        assert res.artifact_bytes is None
        joined_logs = "\n".join(res.logs)
        assert temp_root not in (res.error_message or "")
        assert temp_root not in joined_logs
        assert "vlsi-ref-" not in (res.error_message or "")
        assert "vlsi-ref-" not in joined_logs


def test_main_blocks_file_symlink_escape(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    secret = tmp_path / "host_secret.txt"
    secret.write_text("TOP_SECRET", encoding="utf-8")

    files_dir = tmp_path / "input" / "files"
    files_dir.mkdir(parents=True)
    link_file = files_dir / "leak.v"
    _make_symlink_or_patch(monkeypatch, link_file, secret, is_dir=False)

    job_file = tmp_path / "input" / "job.json"
    job_file.write_text(
        json.dumps(
            {
                "job_id": JOB_ID,
                "revision_id": REV_ID,
                "manifest": {
                    "files": [
                        {
                            "relative_path": "leak.v",
                            "sha256_hash": compute_bytes_sha256(b"TOP_SECRET"),
                        }
                    ]
                },
            }
        ),
        encoding="utf-8",
    )
    output_file = tmp_path / "output" / "reference-report.json"

    exit_code = main(input_file=job_file, output_file=output_file)
    assert exit_code == 1
    assert not output_file.exists()


def test_main_blocks_directory_symlink_escape(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    outside_file = outside_dir / "top.v"
    outside_file.write_bytes(b"module outside; endmodule\n")

    files_dir = tmp_path / "input" / "files"
    files_dir.mkdir(parents=True)
    link_dir = files_dir / "rtl"
    _make_symlink_or_patch(monkeypatch, link_dir, outside_dir, is_dir=True)

    job_file = tmp_path / "input" / "job.json"
    job_file.write_text(
        json.dumps(
            {
                "job_id": JOB_ID,
                "revision_id": REV_ID,
                "manifest": {
                    "files": [
                        {
                            "relative_path": "rtl/top.v",
                            "sha256_hash": compute_bytes_sha256(b"module outside; endmodule\n"),
                        }
                    ]
                },
            }
        ),
        encoding="utf-8",
    )
    output_file = tmp_path / "output" / "reference-report.json"

    exit_code = main(input_file=job_file, output_file=output_file)
    assert exit_code == 1
    assert not output_file.exists()


def test_main_blocks_internal_symlink_inside_files_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    files_dir = tmp_path / "input" / "files"
    files_dir.mkdir(parents=True)
    real_file = files_dir / "real.v"
    real_bytes = b"module real; endmodule\n"
    real_file.write_bytes(real_bytes)
    internal_link = files_dir / "alias.v"
    _make_symlink_or_patch(monkeypatch, internal_link, real_file, is_dir=False)

    sha = compute_bytes_sha256(real_bytes)
    job_file = tmp_path / "input" / "job.json"
    job_file.write_text(
        json.dumps(
            {
                "job_id": JOB_ID,
                "revision_id": REV_ID,
                "manifest": {
                    "files": [
                        {"relative_path": "real.v", "sha256_hash": sha},
                        {"relative_path": "alias.v", "sha256_hash": sha},
                    ]
                },
            }
        ),
        encoding="utf-8",
    )
    output_file = tmp_path / "output" / "reference-report.json"

    exit_code = main(input_file=job_file, output_file=output_file)
    assert exit_code == 1
    assert not output_file.exists()


def test_manifest_digest_succeeds_with_nested_directories() -> None:
    leaf = b"module leaf;\nendmodule\n"
    top = b"module top;\nendmodule\n"
    res = run_manifest_digest(
        job_id=JOB_ID,
        revision_id=REV_ID,
        manifest={
            "file_count": 2,
            "files": [
                {
                    "relative_path": "rtl/sub/block/leaf.sv",
                    "sha256_hash": compute_bytes_sha256(leaf),
                },
                {"relative_path": "rtl/top.sv", "sha256_hash": compute_bytes_sha256(top)},
            ],
        },
        manifest_hash="nested123",
        staged_files={
            "rtl/sub/block/leaf.sv": leaf,
            "rtl/top.sv": top,
        },
    )
    assert res.success is True
    assert res.artifact_bytes is not None
    assert res.summary["file_count"] == 2
    assert res.summary["manifest_file_count"] == 2


def test_manifest_digest_empty_manifest_handling() -> None:
    ok_res = run_manifest_digest(
        job_id=JOB_ID,
        revision_id=REV_ID,
        manifest={"file_count": 0, "files": []},
        manifest_hash="empty123",
        staged_files={},
    )
    assert ok_res.success is True
    assert ok_res.artifact_bytes is not None
    assert ok_res.summary["file_count"] == 0
    assert ok_res.summary["manifest_file_count"] == 0
    assert "Verified empty sealed manifest (0 expected files, 0 staged files)" in ok_res.logs

    extra_res = run_manifest_digest(
        job_id=JOB_ID,
        revision_id=REV_ID,
        manifest={"file_count": 0, "files": []},
        manifest_hash="empty123",
        staged_files={"rtl/rogue.v": b"rogue"},
    )
    assert extra_res.success is False
    assert extra_res.artifact_bytes is None
    assert extra_res.summary["extra_files"] == ["rtl/rogue.v"]


@pytest.mark.parametrize(
    "bad_manifest",
    [
        {},
        {"files": "not-a-list"},
        {"file_count": 2, "files": []},
        {"file_count": True, "files": []},
        {"files": ["not-a-dict"]},
        {"files": [{"sha256_hash": "0" * 64}]},
        {"files": [{"relative_path": "../escape.v", "sha256_hash": "0" * 64}]},
    ],
)
def test_manifest_digest_rejects_malformed_manifest(bad_manifest: dict[str, Any]) -> None:
    res = run_manifest_digest(
        job_id=JOB_ID,
        revision_id=REV_ID,
        manifest=bad_manifest,
        manifest_hash="bad123",
        staged_files={},
    )
    assert res.success is False
    assert res.artifact_bytes is None


def test_manifest_digest_rejects_disallowed_task() -> None:
    res = run_manifest_digest(
        job_id=JOB_ID,
        revision_id=REV_ID,
        manifest={"files": []},
        manifest_hash="abc123",
        task_name="rm -rf /",
    )
    assert res.success is False
    assert res.artifact_bytes is None
    assert "Unsupported reference task" in (res.error_message or "")


def test_security_helpers_block_traversal_symlinks_and_redact_secrets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert normalize_relative_path("rtl//sub\\top.sv") == "rtl/sub/top.sv"
    for bad in (
        "../escape.txt",
        "/etc/passwd",
        "a/../../b",
        "C:/Windows/win.ini",
        "bad\x00.v",
        "   ",
        "a" * 513,
    ):
        with pytest.raises(ValueError):
            normalize_relative_path(bad)
        with pytest.raises(ValueError):
            safe_join_within(tmp_path, bad)

    with pytest.raises(ValueError):
        normalize_relative_path(123)  # type: ignore[arg-type]

    # Symlink prefix inside workspace must fail before resolution
    outside = tmp_path / "outside"
    outside.mkdir()
    ws = tmp_path / "ws"
    ws.mkdir()
    _make_symlink_or_patch(monkeypatch, ws / "linked_dir", outside, is_dir=True)
    with pytest.raises(ValueError, match="Symlinks are not permitted"):
        safe_join_within(ws, "linked_dir/file.v")

    # Symlink workspace root itself must fail
    ws_link = tmp_path / "ws_link"
    _make_symlink_or_patch(monkeypatch, ws_link, ws, is_dir=True)
    with pytest.raises(ValueError, match="Workspace root cannot be a symlink"):
        safe_join_within(ws_link, "top.v")

    redacted = redact_sensitive_text(
        'token=supersecret123 Authorization: Bearer abc.def.ghi {"password": "jsonpw"} '
        "postgresql+psycopg://dbuser:dbpass99@db.local:5432/vlsi "
        "redis://:redispass88@cache.local:6379/0"
    )
    assert "supersecret123" not in redacted
    assert "abc.def.ghi" not in redacted
    assert "jsonpw" not in redacted
    assert "dbpass99" not in redacted
    assert "redispass88" not in redacted
    assert "postgresql+psycopg://dbuser:[REDACTED]@db.local:5432/vlsi" in redacted
    assert "redis://:[REDACTED]@cache.local:6379/0" in redacted
