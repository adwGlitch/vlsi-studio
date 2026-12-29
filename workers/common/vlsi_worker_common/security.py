"""Security primitives shared by cloud workers, reference workers, and self-hosted agents."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

REDACTED = "[REDACTED]"

ALLOWED_REFERENCE_TASKS: frozenset[str] = frozenset({"manifest_digest"})

_SENSITIVE_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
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
    """Scrub secrets, passwords, API keys, and bearer tokens from log strings."""
    cleaned = text
    for pattern, replacement in _SENSITIVE_PATTERNS:
        cleaned = pattern.sub(replacement, cleaned)
    return cleaned


def safe_join_within(base_dir: Path, relative_path: str) -> Path:
    """Resolve ``relative_path`` strictly inside ``base_dir`` or raise ValueError."""
    if not relative_path or "\x00" in relative_path:
        raise ValueError("Invalid relative path")
    normalized = relative_path.replace("\\", "/")
    if normalized.startswith("/") or re.match(r"^[A-Za-z]:", normalized):
        raise ValueError("Absolute paths are not permitted")
    parts = [p for p in normalized.split("/") if p]
    if not parts or any(p in (".", "..") for p in parts):
        raise ValueError("Path traversal segments are not permitted")
    base_resolved = base_dir.resolve()
    target = (base_resolved.joinpath(*parts)).resolve()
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
