"""Security primitives shared by cloud workers, reference workers, and self-hosted agents."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

REDACTED = "[REDACTED]"

ALLOWED_REFERENCE_TASKS: frozenset[str] = frozenset({"manifest_digest"})

_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")
_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:")

_SENSITIVE_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r"://([^:@/\s]+):([^@/\s]+)@"),
        r"://\1:[REDACTED]@",
    ),
    (
        re.compile(r"://:([^@/\s]+)@"),
        r"://:[REDACTED]@",
    ),
    (
        re.compile(r"(?i)(authorization\s*[:=]\s*bearer)\s+([A-Za-z0-9\-._~+/]+=*)"),
        r"\1 [REDACTED]",
    ),
    (
        re.compile(r"(?i)(bearer)\s+([A-Za-z0-9\-._~+/]+=*)"),
        r"\1 [REDACTED]",
    ),
    (
        re.compile(
            r"""(?i)(["']?(?:password|passwd|secret|token|api[_-]?key|authorization)["']?\s*[:=]\s*)(["'])([^"']+)\2"""
        ),
        r"\1\2[REDACTED]\2",
    ),
    (
        re.compile(
            r"(?i)(password|passwd|secret|token|api[_-]?key|authorization)\s*([:=])\s*([^\s,;'\"]+)"
        ),
        r"\1\2[REDACTED]",
    ),
)


def compute_bytes_sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def compute_file_sha256(path: Path, chunk_size: int = 65536) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(chunk_size):
            digest.update(chunk)
    return digest.hexdigest()


def redact_sensitive_text(text: str) -> str:
    """Scrub secrets, passwords, API keys, URL credentials, and bearer tokens from log strings."""
    cleaned = text
    for pattern, replacement in _SENSITIVE_PATTERNS:
        cleaned = pattern.sub(replacement, cleaned)
    return cleaned


def normalize_relative_path(raw_path: str) -> str:
    """Validate and normalize a relative design path; reject traversal and invalid names."""
    if not isinstance(raw_path, str):
        raise ValueError("Relative path must be a string")
    if not raw_path or not raw_path.strip():
        raise ValueError("Relative path cannot be empty")
    if _CONTROL_CHAR_RE.search(raw_path):
        raise ValueError("Relative path contains control characters")

    normalized = raw_path.strip().replace("\\", "/")
    if normalized.startswith("/") or _WINDOWS_DRIVE_RE.match(normalized):
        raise ValueError("Absolute paths are not permitted")

    parts = [part for part in normalized.split("/") if part != ""]
    if not parts or any(part in (".", "..") for part in parts):
        raise ValueError("Path traversal segments are not permitted")

    cleaned = "/".join(parts)
    if len(cleaned) > 512:
        raise ValueError("Relative path exceeds maximum length of 512 chars")
    return cleaned


def safe_join_within(base_dir: Path, relative_path: str) -> Path:
    """Resolve ``relative_path`` strictly inside ``base_dir`` or raise ValueError."""
    if base_dir.is_symlink():
        raise ValueError("Workspace root cannot be a symlink")
    clean = normalize_relative_path(relative_path)
    parts = clean.split("/")
    cur = base_dir
    for part in parts:
        cur = cur / part
        if cur.is_symlink():
            raise ValueError("Symlinks are not permitted in workspace paths")

    base_resolved = base_dir.resolve()
    target = cur.resolve()
    if not target.is_relative_to(base_resolved):
        raise ValueError("Resolved path escapes workspace root")
    return target


def validate_reference_task(task_name: str | None) -> str:
    """Validate that a reference job requests only an allowlisted predefined task."""
    selected = task_name or "manifest_digest"
    if selected not in ALLOWED_REFERENCE_TASKS:
        raise ValueError(
            f"Unsupported reference task '{selected}'. "
            f"Allowed tasks: {sorted(ALLOWED_REFERENCE_TASKS)}"
        )
    return selected
