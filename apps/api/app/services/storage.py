"""S3/MinIO-compatible object storage abstraction with strict server-generated keys."""

from __future__ import annotations

import asyncio
import contextvars
import functools
import hashlib
import logging
import re
import threading
import uuid
from abc import ABC, abstractmethod
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import ParamSpec, TypeVar

import anyio
import boto3
from botocore.client import Config
from botocore.exceptions import BotoCoreError, ClientError

from app.config import Settings, get_settings
from app.errors import AppError

logger = logging.getLogger(__name__)

_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")
_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:")


def validate_and_normalize_relative_path(raw_path: str) -> str:
    """Validate user-supplied relative design path; reject traversal and invalid names."""
    if not raw_path or not raw_path.strip():
        raise AppError(400, "INVALID_FILE_PATH", "File path cannot be empty")
    if _CONTROL_CHAR_RE.search(raw_path):
        raise AppError(400, "INVALID_FILE_PATH", "File path contains control characters")

    normalized = raw_path.strip().replace("\\", "/")
    if normalized.startswith("/") or _WINDOWS_DRIVE_RE.match(normalized):
        raise AppError(400, "INVALID_FILE_PATH", "Absolute file paths are not allowed")

    parts = [part for part in normalized.split("/") if part != ""]
    if not parts or any(part in (".", "..") for part in parts):
        raise AppError(400, "INVALID_FILE_PATH", "Path traversal segments are not allowed")
    cleaned = "/".join(parts)
    if len(cleaned) > 512:
        raise AppError(400, "INVALID_FILE_PATH", "File path exceeds maximum length of 512 chars")
    return cleaned


def build_source_storage_key(
    org_id: uuid.UUID,
    project_id: uuid.UUID,
    revision_id: uuid.UUID,
    file_id: uuid.UUID,
) -> str:
    return f"orgs/{org_id}/projects/{project_id}/revisions/{revision_id}/files/{file_id}"


def build_artifact_storage_key(
    org_id: uuid.UUID,
    project_id: uuid.UUID,
    job_id: uuid.UUID,
    artifact_id: uuid.UUID,
) -> str:
    return f"orgs/{org_id}/projects/{project_id}/jobs/{job_id}/artifacts/{artifact_id}"


@dataclass(slots=True)
class StoredObject:
    bucket: str
    key: str
    size_bytes: int
    sha256_hash: str


class StorageBackend(ABC):
    bucket: str

    @abstractmethod
    def put_bytes(self, key: str, data: bytes, content_type: str) -> StoredObject:
        """Store object bytes under a server-generated key and return metadata."""

    @abstractmethod
    def get_bytes(self, key: str) -> bytes:
        """Fetch object bytes by key."""

    @abstractmethod
    def delete_object(self, key: str) -> None:
        """Remove an object cleanly if it exists."""

    @abstractmethod
    def delete_object_checked(self, key: str) -> bool:
        """Remove an object if it exists; return True if deleted/absent, False on failure."""

    @abstractmethod
    def healthcheck(self) -> tuple[bool, str]:
        """Verify storage backend connectivity."""


class S3StorageBackend(StorageBackend):
    def __init__(self, settings: Settings) -> None:
        self.bucket = settings.s3_bucket
        self._client = boto3.client(
            "s3",
            endpoint_url=settings.s3_endpoint_url,
            aws_access_key_id=settings.s3_access_key,
            aws_secret_access_key=settings.s3_secret_key,
            region_name=settings.s3_region,
            use_ssl=settings.s3_use_ssl,
            config=Config(
                signature_version="s3v4",
                connect_timeout=2,
                read_timeout=5,
                max_pool_connections=20,
                retries={"max_attempts": 2},
                s3={"addressing_style": "path"},
            ),
        )

    def put_bytes(self, key: str, data: bytes, content_type: str) -> StoredObject:
        sha256_hash = hashlib.sha256(data).hexdigest()
        try:
            self._client.put_object(
                Bucket=self.bucket,
                Key=key,
                Body=data,
                ContentType=content_type,
                Metadata={"sha256": sha256_hash},
            )
        except (BotoCoreError, ClientError) as exc:
            raise AppError(
                503, "STORAGE_ERROR", "Object storage write failed", {"detail": type(exc).__name__}
            ) from exc
        return StoredObject(
            bucket=self.bucket, key=key, size_bytes=len(data), sha256_hash=sha256_hash
        )

    def get_bytes(self, key: str) -> bytes:
        try:
            resp = self._client.get_object(Bucket=self.bucket, Key=key)
            return resp["Body"].read()
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "")
            if code in ("NoSuchKey", "404"):
                raise AppError(404, "OBJECT_NOT_FOUND", "Stored object not found") from exc
            raise AppError(503, "STORAGE_ERROR", "Object storage read failed") from exc
        except BotoCoreError as exc:
            raise AppError(503, "STORAGE_ERROR", "Object storage read failed") from exc

    def delete_object_checked(self, key: str) -> bool:
        try:
            self._client.delete_object(Bucket=self.bucket, Key=key)
            return True
        except ClientError as exc:
            code = str(exc.response.get("Error", {}).get("Code", ""))
            if code in ("NoSuchKey", "NotFound", "404"):
                return True
            logger.warning("S3 delete_object failed for key=%s (%s)", key, type(exc).__name__)
            return False
        except BotoCoreError as exc:
            logger.warning("S3 delete_object failed for key=%s (%s)", key, type(exc).__name__)
            return False

    def delete_object(self, key: str) -> None:
        self.delete_object_checked(key)

    def healthcheck(self) -> tuple[bool, str]:
        try:
            self._client.head_bucket(Bucket=self.bucket)
            return True, f"s3:{self.bucket}"
        except (BotoCoreError, ClientError) as exc:
            return False, f"s3_error:{type(exc).__name__}"


class LocalStorageBackend(StorageBackend):
    """Filesystem storage backend for local development and automated test suites only."""

    def __init__(self, root_dir: Path, bucket: str = "local") -> None:
        self.root_dir = root_dir.resolve()
        self.root_dir.mkdir(parents=True, exist_ok=True)
        self.bucket = bucket

    def _resolve_key(self, key: str) -> Path:
        parts = [p for p in key.replace("\\", "/").split("/") if p]
        if not parts or any(p in (".", "..") for p in parts):
            raise AppError(400, "INVALID_STORAGE_KEY", "Invalid storage key")
        # Shard by SHA-256 of the validated server key to avoid Windows MAX_PATH limits
        digest = hashlib.sha256("/".join(parts).encode("utf-8")).hexdigest()
        target = (self.root_dir / digest[:2] / digest).resolve()
        if not target.is_relative_to(self.root_dir):
            raise AppError(400, "INVALID_STORAGE_KEY", "Storage key escapes root directory")
        return target

    def put_bytes(self, key: str, data: bytes, content_type: str) -> StoredObject:
        target = self._resolve_key(key)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        return StoredObject(
            bucket=self.bucket,
            key=key,
            size_bytes=len(data),
            sha256_hash=hashlib.sha256(data).hexdigest(),
        )

    def get_bytes(self, key: str) -> bytes:
        target = self._resolve_key(key)
        if not target.is_file():
            raise AppError(404, "OBJECT_NOT_FOUND", "Stored object not found")
        return target.read_bytes()

    def delete_object_checked(self, key: str) -> bool:
        try:
            target = self._resolve_key(key)
            target.unlink(missing_ok=True)
            return True
        except (OSError, AppError) as exc:
            logger.warning("Local delete_object failed for key=%s (%s)", key, type(exc).__name__)
            return False

    def delete_object(self, key: str) -> None:
        self.delete_object_checked(key)

    def healthcheck(self) -> tuple[bool, str]:
        return self.root_dir.is_dir(), f"local:{self.root_dir.name}"


_P = ParamSpec("_P")
_T = TypeVar("_T")

_storage_override: StorageBackend | None = None
_storage_instance: StorageBackend | None = None
_storage_init_lock = threading.Lock()

_STORAGE_THREADPOOL_LIMIT = 10
_storage_executor: ThreadPoolExecutor | None = None
_executor_guard = threading.Lock()


def _get_storage_executor() -> ThreadPoolExecutor:
    global _storage_executor
    with _executor_guard:
        if _storage_executor is None:
            _storage_executor = ThreadPoolExecutor(
                max_workers=_STORAGE_THREADPOOL_LIMIT,
                thread_name_prefix="vlsi-storage",
            )
        return _storage_executor


async def run_storage_call(fn: Callable[_P, _T], *args: _P.args, **kwargs: _P.kwargs) -> _T:
    """Run a blocking storage call on a hard-capped ThreadPoolExecutor.

    Using a dedicated executor prevents raw asyncio.Task.cancel() from releasing
    a semaphore slot prematurely while a worker thread is still blocked in S3.
    """
    ctx = contextvars.copy_context()
    loop = asyncio.get_running_loop()
    call = functools.partial(fn, *args, **kwargs)
    return await loop.run_in_executor(_get_storage_executor(), ctx.run, call)


async def delete_object_offloop(
    storage: StorageBackend,
    key: str,
    *,
    cleanup_fn: Callable[[StorageBackend, str], None] | None = None,
) -> None:
    """Best-effort shielded off-loop cleanup for an orphaned storage object."""
    ctx = contextvars.copy_context()
    loop = asyncio.get_running_loop()
    executor = _get_storage_executor()

    def _do_cleanup() -> None:
        if cleanup_fn is not None:
            cleanup_fn(storage, key)
        else:
            storage.delete_object_checked(key)

    cf_future = executor.submit(ctx.run, _do_cleanup)
    with anyio.CancelScope(shield=True):
        # Shield against raw Task.cancel() too so a queued delete still executes.
        await asyncio.shield(asyncio.wrap_future(cf_future, loop=loop))


async def put_bytes_offloop(
    storage: StorageBackend,
    key: str,
    data: bytes,
    content_type: str,
    *,
    cleanup_fn: Callable[[StorageBackend, str], None] | None = None,
) -> StoredObject:
    """Upload bytes off-loop with race-free, at-most-once cleanup on cancellation."""
    lock = threading.Lock()
    state = {"cancelled": False, "put_ok": False}
    stored_key = key

    def _run_cleanup(target_key: str) -> None:
        if cleanup_fn is not None:
            cleanup_fn(storage, target_key)
        else:
            storage.delete_object_checked(target_key)

    def _put_and_maybe_cleanup() -> StoredObject | None:
        nonlocal stored_key
        with lock:
            if state["cancelled"]:
                return None
        result = storage.put_bytes(key, data, content_type)
        with lock:
            if state["cancelled"]:
                need_cleanup = True
            else:
                state["put_ok"] = True
                stored_key = result.key
                need_cleanup = False
        if need_cleanup:
            _run_cleanup(result.key)
            return None
        return result

    try:
        stored = await run_storage_call(_put_and_maybe_cleanup)
    except BaseException:
        with lock:
            state["cancelled"] = True
            need_cleanup = state["put_ok"]
            cleanup_key = stored_key
        if need_cleanup:
            await delete_object_offloop(storage, cleanup_key, cleanup_fn=cleanup_fn)
        raise

    if stored is None:
        raise asyncio.CancelledError()
    return stored


def get_storage() -> StorageBackend:
    global _storage_instance
    with _storage_init_lock:
        if _storage_override is not None:
            return _storage_override
        if _storage_instance is None:
            settings = get_settings()
            if settings.storage_backend == "s3":
                _storage_instance = S3StorageBackend(settings)
            else:
                _storage_instance = LocalStorageBackend(Path(settings.local_storage_path))
        return _storage_instance


def set_storage_override(backend: StorageBackend | None) -> None:
    global _storage_override, _storage_instance
    with _storage_init_lock:
        _storage_override = backend
        _storage_instance = None
