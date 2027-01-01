"""Regression tests ensuring S3/local storage uploads never block the ASGI event loop."""

from __future__ import annotations

import asyncio
import hashlib
import io
import threading
import time
import uuid
from collections.abc import Callable, Generator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

import anyio
import httpx
import pytest
from apps.api.tests.conftest import CSRF_HEADERS
from botocore.client import Config
from botocore.exceptions import ClientError, ReadTimeoutError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_session_factory
from app.models import (
    Artifact,
    AuditLog,
    DesignRevision,
    EdaJob,
    JobStatus,
    JobType,
    Project,
    RevisionStatus,
    SourceFile,
    WorkerType,
)
from app.routes import ws as ws_route
from app.services import storage as storage_mod
from app.services.event_bus import event_bus, org_channel
from app.services.job_service import store_job_artifact
from app.services.storage import (
    LocalStorageBackend,
    S3StorageBackend,
    StorageBackend,
    StoredObject,
    build_artifact_storage_key,
    delete_object_offloop,
    put_bytes_offloop,
    run_storage_call,
    set_storage_override,
)

_TEST_S3_ENDPOINT = "http://secret-minio.internal:9000"
_TEST_S3_ACCESS_KEY = "test-access-key-secret"
_TEST_S3_SECRET_KEY = "test-secret-key-do-not-leak"
_TEST_S3_BUCKET = "vlsi-secret-bucket"
_TEST_S3_REGION = "us-east-1"


@dataclass(slots=True)
class _PutCall:
    bucket: str
    key: str
    body: bytes
    content_type: str
    metadata: dict[str, str]
    thread_id: int


@dataclass(slots=True)
class _DeleteCall:
    bucket: str
    key: str
    thread_id: int


@dataclass
class _FakeS3Client:
    """Thread-safe deterministic fake boto3 S3 client with thread-id recording and hooks."""

    client_kwargs: dict[str, Any] = field(default_factory=dict)
    objects: dict[str, tuple[bytes, str, dict[str, str]]] = field(default_factory=dict)
    put_calls: list[_PutCall] = field(default_factory=list)
    delete_calls: list[_DeleteCall] = field(default_factory=list)
    put_hook: Callable[[str], None] | None = None
    put_error: BaseException | None = None
    delete_error: BaseException | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def put_object(
        self,
        *,
        Bucket: str,
        Key: str,
        Body: bytes,
        ContentType: str,
        Metadata: dict[str, str],
    ) -> dict[str, Any]:
        thread_id = threading.get_ident()
        with self._lock:
            hook = self.put_hook
            error = self.put_error
        if hook is not None:
            hook(Key)
        if error is not None:
            raise error
        with self._lock:
            self.objects[Key] = (Body, ContentType, dict(Metadata))
            self.put_calls.append(
                _PutCall(
                    bucket=Bucket,
                    key=Key,
                    body=Body,
                    content_type=ContentType,
                    metadata=dict(Metadata),
                    thread_id=thread_id,
                )
            )
        return {"ETag": f'"{hashlib.md5(Body, usedforsecurity=False).hexdigest()}"'}

    def get_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        _ = Bucket
        with self._lock:
            entry = self.objects.get(Key)
        if entry is None:
            raise ClientError(
                {"Error": {"Code": "NoSuchKey", "Message": "Not found"}},
                "GetObject",
            )
        data, content_type, metadata = entry
        return {"Body": io.BytesIO(data), "ContentType": content_type, "Metadata": metadata}

    def delete_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        thread_id = threading.get_ident()
        with self._lock:
            self.delete_calls.append(_DeleteCall(bucket=Bucket, key=Key, thread_id=thread_id))
            error = self.delete_error
            if error is None:
                self.objects.pop(Key, None)
        if error is not None:
            raise error
        return {}

    def head_bucket(self, *, Bucket: str) -> dict[str, Any]:
        _ = Bucket
        return {}


@dataclass
class _S3TestContext:
    app: Any
    fake_s3: _FakeS3Client
    client_factory_calls: list[tuple[tuple[Any, ...], dict[str, Any]]]
    client_factory_thread_ids: list[int]


@pytest.fixture()
def s3_env(
    isolated_env: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> Generator[_S3TestContext, None, None]:
    fake_s3 = _FakeS3Client()
    factory_calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
    factory_thread_ids: list[int] = []

    def _fake_boto3_client(*args: Any, **kwargs: Any) -> _FakeS3Client:
        factory_thread_ids.append(threading.get_ident())
        fake_s3.client_kwargs = dict(kwargs)
        factory_calls.append((args, dict(kwargs)))
        return fake_s3

    monkeypatch.setenv("VLSI_STORAGE_BACKEND", "s3")
    monkeypatch.setenv("VLSI_S3_ENDPOINT_URL", _TEST_S3_ENDPOINT)
    monkeypatch.setenv("VLSI_S3_ACCESS_KEY", _TEST_S3_ACCESS_KEY)
    monkeypatch.setenv("VLSI_S3_SECRET_KEY", _TEST_S3_SECRET_KEY)
    monkeypatch.setenv("VLSI_S3_REGION", _TEST_S3_REGION)
    monkeypatch.setenv("VLSI_S3_BUCKET", _TEST_S3_BUCKET)
    monkeypatch.setenv("VLSI_S3_USE_SSL", "false")
    monkeypatch.setattr(storage_mod.boto3, "client", _fake_boto3_client)

    get_settings.cache_clear()
    set_storage_override(None)
    try:
        yield _S3TestContext(
            app=isolated_env["app"],
            fake_s3=fake_s3,
            client_factory_calls=factory_calls,
            client_factory_thread_ids=factory_thread_ids,
        )
    finally:
        set_storage_override(None)
        get_settings.cache_clear()


class _FakeWebSocket:
    """Minimal in-process WebSocket double running on the caller's asyncio event loop."""

    def __init__(self, *, cookies: dict[str, str], headers: dict[str, str] | None = None) -> None:
        self.cookies = cookies
        self.headers = headers or {}
        self.accepted = asyncio.Event()
        self.received = asyncio.Event()
        self.closed = asyncio.Event()
        self.close_code: int | None = None
        self.close_reason: str | None = None
        self.messages: list[dict[str, Any]] = []

    async def accept(self) -> None:
        self.accepted.set()

    async def send_json(self, data: dict[str, Any]) -> None:
        self.messages.append(data)
        self.received.set()

    async def close(self, code: int = 1000, reason: str | None = None) -> None:
        self.close_code = code
        self.close_reason = reason
        self.closed.set()


def _make_async_client(app: Any, *, raise_app_exceptions: bool = True) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=raise_app_exceptions)
    return httpx.AsyncClient(transport=transport, base_url="http://test")


async def _register_and_login(
    ac: httpx.AsyncClient,
    email: str,
    full_name: str,
    password: str = "StrongPass#2026",
) -> dict[str, Any]:
    res = await ac.post(
        "/api/v1/auth/register",
        json={"email": email, "full_name": full_name, "password": password},
        headers=CSRF_HEADERS,
    )
    assert res.status_code == 201, res.text
    return cast(dict[str, Any], res.json())


async def _create_org_project_revision(ac: httpx.AsyncClient) -> tuple[str, str, str]:
    suffix = uuid.uuid4().hex[:10]
    await _register_and_login(ac, f"nb-{suffix}@vlsi.example.com", "Nonblocking Engineer")
    orgs_res = await ac.get("/api/v1/organizations")
    assert orgs_res.status_code == 200, orgs_res.text
    org_id = str(orgs_res.json()["items"][0]["id"])

    proj_res = await ac.post(
        "/api/v1/projects",
        json={"organization_id": org_id, "name": f"NB Project {suffix}"},
        headers=CSRF_HEADERS,
    )
    assert proj_res.status_code == 201, proj_res.text
    project_id = str(proj_res.json()["id"])

    rev_res = await ac.post(
        f"/api/v1/projects/{project_id}/revisions",
        json={"label": f"rev-{suffix}"},
        headers=CSRF_HEADERS,
    )
    assert rev_res.status_code == 201, rev_res.text
    return org_id, project_id, str(rev_res.json()["id"])


async def _upload_file(
    ac: httpx.AsyncClient,
    rev_id: str,
    rel_path: str,
    payload: bytes,
    content_type: str = "text/plain",
) -> httpx.Response:
    filename = rel_path.rsplit("/", 1)[-1]
    return await ac.post(
        f"/api/v1/revisions/{rev_id}/files",
        files={"file": (filename, payload, content_type)},
        data={"relative_path": rel_path},
        headers=CSRF_HEADERS,
    )


async def _setup_claimed_self_hosted_job(
    ac: httpx.AsyncClient,
    org_id: str,
    project_id: str,
    rev_id: str,
) -> tuple[str, str, str, str]:
    seal_res = await ac.post(f"/api/v1/revisions/{rev_id}/seal", headers=CSRF_HEADERS)
    assert seal_res.status_code == 200, seal_res.text

    job_res = await ac.post(
        "/api/v1/jobs",
        json={
            "project_id": project_id,
            "revision_id": rev_id,
            "job_type": "REFERENCE",
            "target_worker_type": "SELF_HOSTED",
        },
        headers=CSRF_HEADERS,
    )
    assert job_res.status_code == 201, job_res.text
    job_id = str(job_res.json()["id"])

    prov_res = await ac.post(
        "/api/v1/workers/provision",
        json={
            "organization_id": org_id,
            "name": f"wk-{uuid.uuid4().hex[:8]}",
            "hostname": "worker-node-1",
        },
        headers=CSRF_HEADERS,
    )
    assert prov_res.status_code == 201, prov_res.text
    worker_id = str(prov_res.json()["worker"]["id"])
    worker_token = str(prov_res.json()["worker_token"])

    reg_res = await ac.post(
        "/api/v1/workers/register",
        json={"name": prov_res.json()["worker"]["name"], "hostname": "worker-node-1"},
        headers={"X-Worker-Token": worker_token},
    )
    assert reg_res.status_code == 200, reg_res.text

    claim_res = await ac.post(
        "/api/v1/workers/jobs/claim",
        headers={"X-Worker-Token": worker_token},
    )
    assert claim_res.status_code == 200, claim_res.text
    assert claim_res.json()["job"]["id"] == job_id
    fencing_token = str(claim_res.json()["fencing_token"])
    return job_id, worker_id, worker_token, fencing_token


async def _wait_for_thread_event(event: threading.Event) -> None:
    deadline = time.monotonic() + 3.0
    for _ in range(600):
        if event.is_set():
            return
        if time.monotonic() >= deadline:
            break
        await asyncio.sleep(0.01)
    raise TimeoutError("Timed out waiting for worker thread event")


@pytest.mark.integration
async def test_s3_upload_runs_offloop_and_round_trips(s3_env: _S3TestContext) -> None:
    loop_thread_id = threading.get_ident()
    payload = b"module top(input logic clk, output logic q); assign q = clk; endmodule\n"
    expected_sha = hashlib.sha256(payload).hexdigest()

    async with _make_async_client(s3_env.app) as ac:
        _, _, rev_id = await _create_org_project_revision(ac)
        res = await _upload_file(ac, rev_id, "rtl/top.sv", payload)
        assert res.status_code == 201, res.text
        body = res.json()
        file_id = uuid.UUID(body["id"])
        assert body["sha256_hash"] == expected_sha
        assert body["size_bytes"] == len(payload)

        # Cold-start boto3.client() initialization must run off the event loop thread.
        assert len(s3_env.client_factory_calls) == 1
        assert len(s3_env.client_factory_thread_ids) == 1
        assert s3_env.client_factory_thread_ids[0] != loop_thread_id
        args, kwargs = s3_env.client_factory_calls[0]
        assert args == ("s3",)
        assert isinstance(kwargs["config"], Config)
        cfg = cast(Any, kwargs["config"])
        assert cfg.signature_version == "s3v4"
        assert cfg.connect_timeout == 2
        assert cfg.read_timeout == 5
        assert cfg.max_pool_connections == 20
        assert cfg.retries == {"max_attempts": 2}
        assert cfg.s3 == {"addressing_style": "path"}
        assert kwargs["endpoint_url"] == _TEST_S3_ENDPOINT

        assert isinstance(storage_mod.get_storage(), S3StorageBackend)
        assert len(s3_env.fake_s3.put_calls) == 1
        put_call = s3_env.fake_s3.put_calls[0]
        assert put_call.thread_id != loop_thread_id
        assert put_call.bucket == _TEST_S3_BUCKET
        assert put_call.metadata == {"sha256": expected_sha}
        assert put_call.body == payload

        db = get_session_factory()()
        try:
            sf = db.get(SourceFile, file_id)
            assert sf is not None
            assert sf.sha256_hash == expected_sha
            assert sf.size_bytes == len(payload)
            assert sf.storage_bucket == _TEST_S3_BUCKET
            assert sf.storage_key == put_call.key
        finally:
            db.close()

        dl_res = await ac.get(f"/api/v1/files/{file_id}/download")
        assert dl_res.status_code == 200, dl_res.text
        assert dl_res.content == payload
        assert dl_res.headers["X-Content-SHA256"] == expected_sha


@pytest.mark.integration
@pytest.mark.parametrize(
    ("exc", "expected_detail"),
    [
        (ReadTimeoutError(endpoint_url=f"{_TEST_S3_ENDPOINT}/private"), "ReadTimeoutError"),
        (
            ClientError(
                {
                    "Error": {
                        "Code": "InternalError",
                        "Message": "secret-bucket-failure-detail",
                    }
                },
                "PutObject",
            ),
            "ClientError",
        ),
    ],
)
async def test_s3_timeout_and_client_error_return_503_without_orphan_or_delete(
    s3_env: _S3TestContext,
    exc: BaseException,
    expected_detail: str,
) -> None:
    s3_env.fake_s3.put_error = exc

    async with _make_async_client(s3_env.app) as ac:
        _, _, rev_id = await _create_org_project_revision(ac)
        res = await _upload_file(ac, rev_id, "rtl/fail.sv", b"module fail; endmodule\n")
        assert res.status_code == 503, res.text
        body = res.json()
        assert body["error"]["code"] == "STORAGE_ERROR"
        assert body["error"]["details"] == {"detail": expected_detail}
        assert _TEST_S3_ENDPOINT not in res.text
        assert _TEST_S3_BUCKET not in res.text
        assert _TEST_S3_ACCESS_KEY not in res.text
        assert _TEST_S3_SECRET_KEY not in res.text
        assert "secret-bucket-failure-detail" not in res.text
        assert s3_env.fake_s3.delete_calls == []
        assert s3_env.fake_s3.objects == {}

    db = get_session_factory()()
    try:
        assert db.execute(select(SourceFile)).scalars().all() == []
        audit_rows = (
            db.execute(select(AuditLog).where(AuditLog.action == "file.upload")).scalars().all()
        )
        assert audit_rows == []
    finally:
        db.close()


@pytest.mark.integration
async def test_local_storage_upload_runs_offloop_and_persists(
    isolated_env: dict[str, object],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loop_thread_id = threading.get_ident()
    local_backend = LocalStorageBackend(tmp_path / "local_offloop_store")
    set_storage_override(local_backend)

    put_threads: list[int] = []
    orig_put = LocalStorageBackend.put_bytes

    def _spy_put(
        self: LocalStorageBackend, key: str, data: bytes, content_type: str
    ) -> StoredObject:
        put_threads.append(threading.get_ident())
        return orig_put(self, key, data, content_type)

    monkeypatch.setattr(LocalStorageBackend, "put_bytes", _spy_put)

    payload = b"module local_ok(output logic y); assign y = 1'b1; endmodule\n"
    expected_sha = hashlib.sha256(payload).hexdigest()
    app = isolated_env["app"]

    async with _make_async_client(app) as ac:
        _, _, rev_id = await _create_org_project_revision(ac)
        res = await _upload_file(ac, rev_id, "rtl/local_ok.sv", payload)
        assert res.status_code == 201, res.text
        file_id = uuid.UUID(res.json()["id"])
        assert res.json()["sha256_hash"] == expected_sha

        assert len(put_threads) == 1
        assert put_threads[0] != loop_thread_id

        db = get_session_factory()()
        try:
            sf = db.get(SourceFile, file_id)
            assert sf is not None
            disk_path = local_backend._resolve_key(sf.storage_key)
            assert disk_path.is_file()
            assert disk_path.read_bytes() == payload
        finally:
            db.close()

        dl_res = await ac.get(f"/api/v1/files/{file_id}/download")
        assert dl_res.status_code == 200, dl_res.text
        assert dl_res.content == payload
        assert dl_res.headers["X-Content-SHA256"] == expected_sha


@pytest.mark.integration
async def test_event_loop_responsive_during_slow_s3_file_upload(s3_env: _S3TestContext) -> None:
    loop_thread_id = threading.get_ident()
    entered = threading.Event()
    release = threading.Event()

    def _block_put(_key: str) -> None:
        entered.set()
        assert release.wait(timeout=5.0), "release event was not set"

    s3_env.fake_s3.put_hook = _block_put
    payload = b"module slow_file; endmodule\n"
    expected_sha = hashlib.sha256(payload).hexdigest()

    async with _make_async_client(s3_env.app) as ac:
        _, _, rev_id = await _create_org_project_revision(ac)
        upload_task = asyncio.create_task(_upload_file(ac, rev_id, "rtl/slow.sv", payload))
        try:
            await _wait_for_thread_event(entered)

            t0 = time.monotonic()
            await asyncio.sleep(0.05)
            health_res = await ac.get("/api/v1/health")
            elapsed = time.monotonic() - t0

            assert health_res.status_code == 200, health_res.text
            assert elapsed < 1.0
            assert upload_task.done() is False
        finally:
            release.set()

        upload_res = await upload_task
        assert upload_res.status_code == 201, upload_res.text
        assert upload_res.json()["sha256_hash"] == expected_sha
        assert len(s3_env.fake_s3.put_calls) == 1
        assert s3_env.fake_s3.put_calls[0].thread_id != loop_thread_id


@pytest.mark.integration
async def test_event_loop_responsive_during_slow_s3_worker_artifact_upload(
    s3_env: _S3TestContext,
) -> None:
    loop_thread_id = threading.get_ident()
    entered = threading.Event()
    release = threading.Event()

    def _block_put(_key: str) -> None:
        entered.set()
        assert release.wait(timeout=5.0), "release event was not set"

    artifact_bytes = b'{"status":"ok","summary":"manifest_digest"}\n'
    expected_sha = hashlib.sha256(artifact_bytes).hexdigest()

    async with _make_async_client(s3_env.app) as ac:
        org_id, project_id, rev_id = await _create_org_project_revision(ac)
        job_id, _, worker_token, fencing_token = await _setup_claimed_self_hosted_job(
            ac, org_id, project_id, rev_id
        )

        s3_env.fake_s3.put_hook = _block_put
        upload_task = asyncio.create_task(
            ac.post(
                f"/api/v1/workers/jobs/{job_id}/artifacts",
                files={"file": ("report.json", artifact_bytes, "application/json")},
                data={"artifact_type": "reference_report"},
                headers={"X-Worker-Token": worker_token, "X-Job-Fencing-Token": fencing_token},
            )
        )
        try:
            await _wait_for_thread_event(entered)

            t0 = time.monotonic()
            await asyncio.sleep(0.05)
            health_res = await ac.get("/api/v1/health")
            elapsed = time.monotonic() - t0

            assert health_res.status_code == 200, health_res.text
            assert elapsed < 1.0
            assert upload_task.done() is False
        finally:
            release.set()

        upload_res = await upload_task
        assert upload_res.status_code == 201, upload_res.text
        artifact_body = upload_res.json()
        assert artifact_body["sha256_hash"] == expected_sha
        assert len(s3_env.fake_s3.put_calls) == 1
        put_call = s3_env.fake_s3.put_calls[0]
        assert put_call.thread_id != loop_thread_id
        assert put_call.metadata == {"sha256": expected_sha}

        db = get_session_factory()()
        try:
            art = db.get(Artifact, uuid.UUID(artifact_body["id"]))
            assert art is not None
            assert art.storage_key == put_call.key
            assert art.sha256_hash == expected_sha
        finally:
            db.close()


@pytest.mark.integration
async def test_websocket_receives_events_during_slow_s3_upload(s3_env: _S3TestContext) -> None:
    entered = threading.Event()
    release = threading.Event()

    def _block_put(_key: str) -> None:
        entered.set()
        assert release.wait(timeout=5.0), "release event was not set"

    s3_env.fake_s3.put_hook = _block_put

    async with _make_async_client(s3_env.app) as ac:
        org_id, _, rev_id = await _create_org_project_revision(ac)
        access_cookie_name = get_settings().access_cookie_name
        access_token = ac.cookies.get(access_cookie_name)
        assert access_token is not None

        fake_ws = _FakeWebSocket(cookies={access_cookie_name: access_token})
        ws_task = asyncio.create_task(ws_route.org_events_stream(cast(Any, fake_ws)))
        upload_task: asyncio.Task[httpx.Response] | None = None
        try:
            await asyncio.wait_for(fake_ws.accepted.wait(), timeout=2.0)
            channel = org_channel(org_id)
            deadline = time.monotonic() + 2.0
            while not event_bus._memory_subscribers.get(channel):
                assert time.monotonic() < deadline, "WebSocket did not register subscriber"
                await asyncio.sleep(0.01)

            upload_task = asyncio.create_task(
                _upload_file(ac, rev_id, "rtl/ws_concurrent.sv", b"module ws_test; endmodule\n")
            )
            await _wait_for_thread_event(entered)

            event_bus.publish_sync(
                [channel],
                {"channel": "job", "event": "TEST_PING", "message": "pong"},
            )
            await asyncio.wait_for(fake_ws.received.wait(), timeout=1.0)

            assert upload_task.done() is False
            assert len(fake_ws.messages) == 1
            assert fake_ws.messages[0]["event"] == "TEST_PING"
            assert fake_ws.messages[0]["message"] == "pong"
        finally:
            release.set()
            if upload_task is not None:
                upload_res = await upload_task
                assert upload_res.status_code == 201, upload_res.text
            ws_task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await ws_task


@pytest.mark.integration
async def test_concurrent_s3_uploads_run_in_parallel_on_worker_threads(
    s3_env: _S3TestContext,
) -> None:
    loop_thread_id = threading.get_ident()
    barrier = threading.Barrier(3, timeout=5.0)

    def _wait_at_barrier(_key: str) -> None:
        barrier.wait()

    s3_env.fake_s3.put_hook = _wait_at_barrier

    files = [
        ("rtl/a.sv", b"module a; endmodule\n"),
        ("rtl/b.sv", b"module b; endmodule\n"),
        ("rtl/c.sv", b"module c; endmodule\n"),
    ]

    async with _make_async_client(s3_env.app) as ac:
        _, _, rev_id = await _create_org_project_revision(ac)
        responses = await asyncio.gather(
            *[_upload_file(ac, rev_id, rel_path, body) for rel_path, body in files]
        )

    assert [r.status_code for r in responses] == [201, 201, 201]
    assert len(s3_env.fake_s3.put_calls) == 3
    put_threads = [call.thread_id for call in s3_env.fake_s3.put_calls]
    assert loop_thread_id not in put_threads
    assert len(set(put_threads)) == 3

    expected_by_path = {path: hashlib.sha256(body).hexdigest() for path, body in files}
    for res, (rel_path, body) in zip(responses, files, strict=True):
        item = res.json()
        assert item["relative_path"] == rel_path
        assert item["sha256_hash"] == expected_by_path[rel_path]
        assert item["size_bytes"] == len(body)

    db = get_session_factory()()
    try:
        rows = (
            db.execute(
                select(SourceFile)
                .where(SourceFile.revision_id == uuid.UUID(rev_id))
                .order_by(SourceFile.relative_path.asc())
            )
            .scalars()
            .all()
        )
        assert len(rows) == 3
        for row in rows:
            assert row.sha256_hash == expected_by_path[row.relative_path]
            stored_body, _, metadata = s3_env.fake_s3.objects[row.storage_key]
            assert metadata == {"sha256": row.sha256_hash}
            assert hashlib.sha256(stored_body).hexdigest() == row.sha256_hash
    finally:
        db.close()


@pytest.mark.integration
async def test_slow_s3_upload_vs_seal_race_deletes_orphan_offloop(
    s3_env: _S3TestContext,
) -> None:
    loop_thread_id = threading.get_ident()
    entered = threading.Event()
    release = threading.Event()

    def _block_put(_key: str) -> None:
        entered.set()
        assert release.wait(timeout=5.0), "release event was not set"

    s3_env.fake_s3.put_hook = _block_put

    async with _make_async_client(s3_env.app) as ac:
        _, _, rev_id = await _create_org_project_revision(ac)
        upload_task = asyncio.create_task(
            _upload_file(ac, rev_id, "rtl/raced.sv", b"module raced; endmodule\n")
        )
        try:
            await _wait_for_thread_event(entered)

            seal_res = await ac.post(f"/api/v1/revisions/{rev_id}/seal", headers=CSRF_HEADERS)
            assert seal_res.status_code == 200, seal_res.text
            seal_body = seal_res.json()
            assert seal_body["status"] == "SEALED"
            assert seal_body["file_count"] == 0
            assert seal_body["manifest_json"]["file_count"] == 0
            assert seal_body["manifest_json"]["files"] == []
            assert upload_task.done() is False
        finally:
            release.set()

        upload_res = await upload_task
        assert upload_res.status_code == 409, upload_res.text
        assert upload_res.json()["error"]["code"] == "REVISION_IMMUTABLE"

    assert len(s3_env.fake_s3.put_calls) == 1
    assert len(s3_env.fake_s3.delete_calls) == 1
    delete_call = s3_env.fake_s3.delete_calls[0]
    assert delete_call.key == s3_env.fake_s3.put_calls[0].key
    assert delete_call.thread_id != loop_thread_id
    assert s3_env.fake_s3.objects == {}

    db = get_session_factory()()
    try:
        rev = db.get(DesignRevision, uuid.UUID(rev_id))
        assert rev is not None
        assert rev.status == RevisionStatus.SEALED
        assert rev.manifest_json["file_count"] == 0
        assert (
            db.execute(select(SourceFile).where(SourceFile.revision_id == rev.id)).scalars().all()
            == []
        )
    finally:
        db.close()


@pytest.mark.integration
async def test_concurrent_duplicate_path_upload_race_deletes_loser_offloop(
    s3_env: _S3TestContext,
) -> None:
    loop_thread_id = threading.get_ident()
    barrier = threading.Barrier(2, timeout=5.0)

    def _wait_at_barrier(_key: str) -> None:
        barrier.wait()

    s3_env.fake_s3.put_hook = _wait_at_barrier
    payload_a = b"module dup_a; endmodule\n"
    payload_b = b"module dup_b; endmodule\n"

    async with _make_async_client(s3_env.app) as ac:
        _, _, rev_id = await _create_org_project_revision(ac)
        responses = await asyncio.gather(
            _upload_file(ac, rev_id, "rtl/dup_race.sv", payload_a),
            _upload_file(ac, rev_id, "rtl/dup_race.sv", payload_b),
        )

    by_status = {r.status_code: r for r in responses}
    assert sorted(r.status_code for r in responses) == [201, 409]
    assert by_status[409].json()["error"]["code"] == "DUPLICATE_FILE_PATH"

    winner_body = by_status[201].json()
    winner_id = uuid.UUID(winner_body["id"])
    assert len(s3_env.fake_s3.put_calls) == 2
    assert len(s3_env.fake_s3.delete_calls) == 1
    delete_call = s3_env.fake_s3.delete_calls[0]
    assert delete_call.thread_id != loop_thread_id

    db = get_session_factory()()
    try:
        rows = (
            db.execute(select(SourceFile).where(SourceFile.revision_id == uuid.UUID(rev_id)))
            .scalars()
            .all()
        )
        assert len(rows) == 1
        winner = rows[0]
        assert winner.id == winner_id
        assert delete_call.key != winner.storage_key
        assert list(s3_env.fake_s3.objects.keys()) == [winner.storage_key]
        stored_body, _, metadata = s3_env.fake_s3.objects[winner.storage_key]
        assert stored_body in (payload_a, payload_b)
        assert winner.sha256_hash == hashlib.sha256(stored_body).hexdigest()
        assert metadata == {"sha256": winner.sha256_hash}
    finally:
        db.close()


@pytest.mark.integration
async def test_slow_s3_worker_artifact_vs_job_cancel_deletes_orphan_offloop(
    s3_env: _S3TestContext,
) -> None:
    loop_thread_id = threading.get_ident()
    entered = threading.Event()
    release = threading.Event()

    def _block_put(_key: str) -> None:
        entered.set()
        assert release.wait(timeout=5.0), "release event was not set"

    async with _make_async_client(s3_env.app) as ac:
        org_id, project_id, rev_id = await _create_org_project_revision(ac)
        job_id, _, worker_token, fencing_token = await _setup_claimed_self_hosted_job(
            ac, org_id, project_id, rev_id
        )

        s3_env.fake_s3.put_hook = _block_put
        upload_task = asyncio.create_task(
            ac.post(
                f"/api/v1/workers/jobs/{job_id}/artifacts",
                files={"file": ("report.json", b'{"status":"late"}\n', "application/json")},
                data={"artifact_type": "reference_report"},
                headers={"X-Worker-Token": worker_token, "X-Job-Fencing-Token": fencing_token},
            )
        )
        try:
            await _wait_for_thread_event(entered)

            cancel_res = await ac.post(f"/api/v1/jobs/{job_id}/cancel", headers=CSRF_HEADERS)
            assert cancel_res.status_code == 200, cancel_res.text
            assert cancel_res.json()["status"] == "CANCELLED"
            assert upload_task.done() is False
        finally:
            release.set()

        upload_res = await upload_task
        assert upload_res.status_code == 409, upload_res.text
        assert upload_res.json()["error"]["code"] == "JOB_TERMINAL"

    assert len(s3_env.fake_s3.put_calls) == 1
    assert len(s3_env.fake_s3.delete_calls) == 1
    delete_call = s3_env.fake_s3.delete_calls[0]
    assert delete_call.key == s3_env.fake_s3.put_calls[0].key
    assert delete_call.thread_id != loop_thread_id
    assert s3_env.fake_s3.objects == {}

    db = get_session_factory()()
    try:
        job = db.get(EdaJob, uuid.UUID(job_id))
        assert job is not None
        assert job.status == JobStatus.CANCELLED
        assert db.execute(select(Artifact)).scalars().all() == []
    finally:
        db.close()


@pytest.mark.integration
async def test_file_upload_db_commit_failure_deletes_s3_object_offloop(
    s3_env: _S3TestContext,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loop_thread_id = threading.get_ident()
    original_commit = Session.commit

    def _fail_source_file_commit(self: Session) -> None:
        if any(isinstance(obj, SourceFile) for obj in self.new):
            raise RuntimeError("simulated source file commit failure")
        original_commit(self)

    async with _make_async_client(s3_env.app, raise_app_exceptions=False) as ac:
        _, _, rev_id = await _create_org_project_revision(ac)
        with monkeypatch.context() as mp:
            mp.setattr(Session, "commit", _fail_source_file_commit)
            res = await _upload_file(ac, rev_id, "rtl/db_fail.sv", b"module db_fail; endmodule\n")

    assert res.status_code == 500, res.text
    assert len(s3_env.fake_s3.put_calls) == 1
    assert len(s3_env.fake_s3.delete_calls) == 1
    delete_call = s3_env.fake_s3.delete_calls[0]
    assert delete_call.key == s3_env.fake_s3.put_calls[0].key
    assert delete_call.thread_id != loop_thread_id
    assert s3_env.fake_s3.objects == {}

    db = get_session_factory()()
    try:
        assert db.execute(select(SourceFile)).scalars().all() == []
        audit_rows = (
            db.execute(select(AuditLog).where(AuditLog.action == "file.upload")).scalars().all()
        )
        assert audit_rows == []
    finally:
        db.close()


@pytest.mark.integration
async def test_worker_artifact_db_commit_failure_deletes_s3_object_offloop(
    s3_env: _S3TestContext,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loop_thread_id = threading.get_ident()
    original_commit = Session.commit

    def _fail_artifact_commit(self: Session) -> None:
        # store_job_artifact() calls db.flush(), moving Artifact from .new to .identity_map.
        if any(isinstance(obj, Artifact) for obj in (*self.new, *self.identity_map.values())):
            raise RuntimeError("simulated artifact commit failure")
        original_commit(self)

    async with _make_async_client(s3_env.app, raise_app_exceptions=False) as ac:
        org_id, project_id, rev_id = await _create_org_project_revision(ac)
        job_id, _, worker_token, fencing_token = await _setup_claimed_self_hosted_job(
            ac, org_id, project_id, rev_id
        )
        with monkeypatch.context() as mp:
            mp.setattr(Session, "commit", _fail_artifact_commit)
            res = await ac.post(
                f"/api/v1/workers/jobs/{job_id}/artifacts",
                files={"file": ("report.json", b'{"ok":false}\n', "application/json")},
                data={"artifact_type": "reference_report"},
                headers={"X-Worker-Token": worker_token, "X-Job-Fencing-Token": fencing_token},
            )

    assert res.status_code == 500, res.text
    assert len(s3_env.fake_s3.put_calls) == 1
    assert len(s3_env.fake_s3.delete_calls) == 1
    delete_call = s3_env.fake_s3.delete_calls[0]
    assert delete_call.key == s3_env.fake_s3.put_calls[0].key
    assert delete_call.thread_id != loop_thread_id
    assert s3_env.fake_s3.objects == {}

    db = get_session_factory()()
    try:
        assert db.execute(select(Artifact)).scalars().all() == []
    finally:
        db.close()


class _RecordingStorage(StorageBackend):
    """Minimal in-memory StorageBackend recording exact PUT/DELETE ordering and thread IDs."""

    def __init__(self) -> None:
        self.bucket = "recording"
        self.events: list[tuple[str, str]] = []
        self.put_threads: list[int] = []
        self.delete_threads: list[int] = []
        self.objects: dict[str, bytes] = {}
        self.on_put: Callable[[str], None] | None = None
        self.on_delete: Callable[[str], None] | None = None
        self._lock = threading.Lock()

    def put_bytes(self, key: str, data: bytes, content_type: str) -> StoredObject:
        _ = content_type
        with self._lock:
            self.events.append(("put_start", key))
            self.put_threads.append(threading.get_ident())
            hook = self.on_put
        if hook is not None:
            hook(key)
        with self._lock:
            self.objects[key] = data
            self.events.append(("put_end", key))
        return StoredObject(
            bucket=self.bucket,
            key=key,
            size_bytes=len(data),
            sha256_hash=hashlib.sha256(data).hexdigest(),
        )

    def get_bytes(self, key: str) -> bytes:
        with self._lock:
            return self.objects[key]

    def delete_object(self, key: str) -> None:
        self.delete_object_checked(key)

    def delete_object_checked(self, key: str) -> bool:
        with self._lock:
            self.events.append(("delete", key))
            self.delete_threads.append(threading.get_ident())
            self.objects.pop(key, None)
            hook = self.on_delete
        if hook is not None:
            hook(key)
        return True

    def healthcheck(self) -> tuple[bool, str]:
        return True, "recording:ok"


@pytest.mark.integration
async def test_put_bytes_offloop_pre_cancelled_skips_put_and_delete() -> None:
    storage = _RecordingStorage()
    key = "orgs/o/projects/p/revisions/r/files/pre-cancel"

    # Case 1: Task cancelled before its first step.
    task = asyncio.create_task(put_bytes_offloop(storage, key, b"data", "text/plain"))
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert storage.events == []
    assert storage.objects == {}

    # Case 2: Task cancelled while deterministically queued behind the saturated
    # ThreadPoolExecutor(max_workers=10).
    executor = storage_mod._get_storage_executor()
    all_started = threading.Event()
    release_blockers = threading.Event()
    lock = threading.Lock()
    entered_count = 0

    def _occupy_slot() -> None:
        nonlocal entered_count
        assert threading.current_thread().name.startswith("vlsi-storage")
        with lock:
            entered_count += 1
            if entered_count == storage_mod._STORAGE_THREADPOOL_LIMIT:
                all_started.set()
        assert release_blockers.wait(timeout=5.0)

    blockers = [
        asyncio.create_task(run_storage_call(_occupy_slot))
        for _ in range(storage_mod._STORAGE_THREADPOOL_LIMIT)
    ]
    try:
        await _wait_for_thread_event(all_started)
        queued_task = asyncio.create_task(
            put_bytes_offloop(storage, f"{key}-queued", b"queued", "text/plain")
        )
        await asyncio.sleep(0.02)
        assert storage.events == []
        queued_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await queued_task
        assert executor._work_queue.qsize() >= 1
    finally:
        release_blockers.set()
        await asyncio.gather(*blockers)

    # Drain FIFO executor queue so the cancelled 11th callable definitely executes its guard.
    await run_storage_call(lambda: None)
    assert storage.events == []
    assert storage.objects == {}


@pytest.mark.integration
async def test_raw_task_cancel_cannot_bypass_storage_executor_cap() -> None:
    storage = _RecordingStorage()
    cap = storage_mod._STORAGE_THREADPOOL_LIMIT
    all_ten_entered = threading.Event()
    all_ten_deleted = threading.Event()
    eleventh_entered = threading.Event()
    release_blockers = threading.Event()
    lock = threading.Lock()
    entered_count = 0
    deleted_cancelled_count = 0
    cancelled_keys = [f"orgs/o/projects/p/revisions/r/files/cap-{i}" for i in range(cap)]
    eleventh_key = "orgs/o/projects/p/revisions/r/files/cap-11"

    def _on_put(key: str) -> None:
        nonlocal entered_count
        if key == eleventh_key:
            eleventh_entered.set()
            return
        with lock:
            entered_count += 1
            if entered_count == cap:
                all_ten_entered.set()
        assert release_blockers.wait(timeout=5.0)

    def _on_delete(key: str) -> None:
        nonlocal deleted_cancelled_count
        if key in cancelled_keys:
            with lock:
                deleted_cancelled_count += 1
                if deleted_cancelled_count == cap:
                    all_ten_deleted.set()

    storage.on_put = _on_put
    storage.on_delete = _on_delete

    tasks = [
        asyncio.create_task(put_bytes_offloop(storage, k, b"slot", "text/plain"))
        for k in cancelled_keys
    ]
    eleventh_task: asyncio.Task[StoredObject] | None = None
    try:
        await _wait_for_thread_event(all_ten_entered)
        for t in tasks:
            t.cancel()
        results = await asyncio.gather(*tasks, return_exceptions=True)
        assert all(isinstance(r, asyncio.CancelledError) for r in results)

        eleventh_task = asyncio.create_task(
            put_bytes_offloop(storage, eleventh_key, b"eleventh", "text/plain")
        )
        await asyncio.sleep(0.05)
        # Hard cap holds even after all 10 awaiting tasks were raw-cancelled.
        assert eleventh_entered.is_set() is False
        assert eleventh_task.done() is False
        assert all(k != eleventh_key for _, k in storage.events)
    finally:
        release_blockers.set()
        if eleventh_task is not None:
            eleventh_stored = await eleventh_task
            assert eleventh_stored.key == eleventh_key

    await _wait_for_thread_event(all_ten_deleted)
    await asyncio.sleep(0.02)
    for k in cancelled_keys:
        assert storage.events.count(("put_start", k)) == 1
        assert storage.events.count(("put_end", k)) == 1
        assert storage.events.count(("delete", k)) == 1
        assert k not in storage.objects
    assert storage.events.count(("put_start", eleventh_key)) == 1
    assert storage.events.count(("delete", eleventh_key)) == 0
    assert storage.objects[eleventh_key] == b"eleventh"


@pytest.mark.integration
async def test_put_bytes_offloop_cancel_mid_put_defers_single_delete_until_put_ends() -> None:
    loop_thread_id = threading.get_ident()
    storage = _RecordingStorage()
    put_entered = threading.Event()
    release_put = threading.Event()
    cleanup_done = threading.Event()

    def _pause(_key: str) -> None:
        put_entered.set()
        assert release_put.wait(timeout=5.0), "release_put was not set"

    storage.on_put = _pause
    storage.on_delete = lambda _key: cleanup_done.set()
    key = "orgs/o/projects/p/revisions/r/files/mid-cancel"

    task = asyncio.create_task(put_bytes_offloop(storage, key, b"payload", "text/plain"))
    try:
        await _wait_for_thread_event(put_entered)
        task.cancel()
        # Give the event loop ticks while PUT is still blocked: DELETE must NOT run yet.
        # Note: raw asyncio.Task.cancel() cancels the awaited future even with
        # anyio CancelScope(shield=True), so put_bytes_offloop's threading.Lock defers
        # cleanup to the worker thread immediately after put_bytes() returns.
        await asyncio.sleep(0.05)
        assert storage.events == [("put_start", key)]
    finally:
        release_put.set()

    with pytest.raises(asyncio.CancelledError):
        await task

    await _wait_for_thread_event(cleanup_done)
    await asyncio.sleep(0.02)
    assert storage.events == [("put_start", key), ("put_end", key), ("delete", key)]
    assert len(storage.delete_threads) == 1
    assert storage.delete_threads[0] != loop_thread_id
    assert storage.objects == {}


@pytest.mark.integration
async def test_put_bytes_offloop_cancel_after_put_ok_deletes_once_shielded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loop_thread_id = threading.get_ident()
    storage = _RecordingStorage()
    delete_finished = threading.Event()
    key = "orgs/o/projects/p/revisions/r/files/after-put-ok"
    real_run_storage_call = storage_mod.run_storage_call
    injected = False

    def _slow_delete(_key: str) -> None:
        # Delay slightly so an unshielded await inside a cancelled CancelScope
        # would abort before cleanup completes.
        threading.Event().wait(0.05)
        delete_finished.set()

    storage.on_delete = _slow_delete

    with anyio.CancelScope() as scope:

        async def _cancel_after_put(fn: Any, *args: Any, **kwargs: Any) -> Any:
            nonlocal injected
            result = await real_run_storage_call(fn, *args, **kwargs)
            if not injected:
                injected = True
                scope.cancel()
                raise asyncio.CancelledError()
            return result

        monkeypatch.setattr(storage_mod, "run_storage_call", _cancel_after_put)

        with pytest.raises(asyncio.CancelledError):
            await put_bytes_offloop(storage, key, b"payload", "text/plain")

    assert scope.cancel_called is True
    assert delete_finished.is_set() is True
    assert storage.events == [("put_start", key), ("put_end", key), ("delete", key)]
    assert len(storage.delete_threads) == 1
    assert storage.delete_threads[0] != loop_thread_id
    assert storage.objects == {}


@pytest.mark.integration
async def test_delete_object_offloop_raw_task_cancel_still_executes_queued_delete() -> None:
    loop_thread_id = threading.get_ident()
    storage = _RecordingStorage()
    delete_done = threading.Event()
    storage.on_delete = lambda _key: delete_done.set()

    all_started = threading.Event()
    release_blockers = threading.Event()
    lock = threading.Lock()
    entered_count = 0

    def _occupy_slot() -> None:
        nonlocal entered_count
        with lock:
            entered_count += 1
            if entered_count == storage_mod._STORAGE_THREADPOOL_LIMIT:
                all_started.set()
        assert release_blockers.wait(timeout=5.0)

    key = "orgs/o/projects/p/revisions/r/files/queued-delete"
    blockers = [
        asyncio.create_task(run_storage_call(_occupy_slot))
        for _ in range(storage_mod._STORAGE_THREADPOOL_LIMIT)
    ]
    try:
        await _wait_for_thread_event(all_started)
        del_task = asyncio.create_task(delete_object_offloop(storage, key))
        await asyncio.sleep(0.02)
        del_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await del_task
        # While all 10 executor workers remain blocked, the delete is still queued.
        assert storage.events == []
    finally:
        release_blockers.set()
        await asyncio.gather(*blockers)

    await _wait_for_thread_event(delete_done)
    await asyncio.sleep(0.02)
    assert storage.events == [("delete", key)]
    assert len(storage.delete_threads) == 1
    assert storage.delete_threads[0] != loop_thread_id
    assert key not in storage.objects


@pytest.mark.integration
def test_store_job_artifact_validates_preuploaded_stored_object(
    isolated_env: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _ = isolated_env
    storage = _RecordingStorage()
    set_storage_override(storage)
    db = get_session_factory()()
    try:
        from app.models import Organization, User

        user = User(
            email=f"art-{uuid.uuid4().hex[:8]}@vlsi.example.com",
            full_name="Artifact Tester",
            password_hash="hashed",
            is_active=True,
        )
        db.add(user)
        db.flush()
        org = Organization(
            name="Art Org",
            slug=f"art-org-{uuid.uuid4().hex[:8]}",
            created_by=user.id,
        )
        db.add(org)
        db.flush()
        proj = Project(
            organization_id=org.id,
            name="Art Proj",
            slug=f"art-proj-{uuid.uuid4().hex[:8]}",
            created_by=user.id,
        )
        db.add(proj)
        db.flush()
        rev = DesignRevision(
            project_id=proj.id,
            revision_number=1,
            label="r1",
            status=RevisionStatus.SEALED,
            created_by=user.id,
        )
        db.add(rev)
        db.flush()
        job = EdaJob(
            organization_id=org.id,
            project_id=proj.id,
            revision_id=rev.id,
            submitted_by=user.id,
            job_type=JobType.REFERENCE,
            status=JobStatus.RUNNING,
            payload_json={"target_worker_type": WorkerType.SELF_HOSTED.value},
            config_json={},
            max_retries=2,
            timeout_seconds=300,
        )
        db.add(job)
        db.commit()

        data = b'{"result":42}\n'
        sha = hashlib.sha256(data).hexdigest()
        artifact_id = uuid.uuid4()
        valid_key = build_artifact_storage_key(org.id, proj.id, job.id, artifact_id)

        with pytest.raises(ValueError, match="artifact_id is required"):
            store_job_artifact(
                db,
                job=job,
                name="a.json",
                data=data,
                stored=StoredObject("recording", valid_key, len(data), sha),
            )

        with pytest.raises(ValueError, match=r"stored\.key does not match"):
            store_job_artifact(
                db,
                job=job,
                name="a.json",
                data=data,
                artifact_id=artifact_id,
                stored=StoredObject("recording", "wrong/key", len(data), sha),
            )

        with pytest.raises(ValueError, match="len\\(data\\) does not match"):
            store_job_artifact(
                db,
                job=job,
                name="a.json",
                data=data,
                artifact_id=artifact_id,
                stored=StoredObject("recording", valid_key, len(data) + 5, sha),
            )

        # When caller passes stored, flush failure leaves cleanup to the caller.
        def _fail_flush() -> None:
            raise RuntimeError("flush failed")

        monkeypatch.setattr(db, "flush", _fail_flush)
        with pytest.raises(RuntimeError, match="flush failed"):
            store_job_artifact(
                db,
                job=job,
                name="a.json",
                data=data,
                artifact_id=artifact_id,
                stored=StoredObject("recording", valid_key, len(data), sha),
            )
        assert storage.events == []
    finally:
        db.close()


@pytest.mark.integration
async def test_authz_and_validation_reject_before_put_object(s3_env: _S3TestContext) -> None:
    max_bytes = get_settings().max_upload_bytes
    async with (
        _make_async_client(s3_env.app) as owner_ac,
        _make_async_client(s3_env.app) as viewer_ac,
        _make_async_client(s3_env.app) as org_b_ac,
    ):
        org_a_id, proj_a_id, rev_a_id = await _create_org_project_revision(owner_ac)

        # Create a separate sealed revision in Org A for job + wrong worker test.
        sealed_res = await owner_ac.post(
            f"/api/v1/projects/{proj_a_id}/revisions",
            json={"label": "rev-sealed-authz"},
            headers=CSRF_HEADERS,
        )
        assert sealed_res.status_code == 201, sealed_res.text
        job_rev_id = str(sealed_res.json()["id"])
        job_id, _, _worker_a_token, _fencing_token = await _setup_claimed_self_hosted_job(
            owner_ac, org_a_id, proj_a_id, job_rev_id
        )

        # Register Org A VIEWER and add to Org A.
        viewer_email = f"viewer-{uuid.uuid4().hex[:8]}@vlsi.example.com"
        await _register_and_login(viewer_ac, viewer_email, "Org A Viewer")
        add_member = await owner_ac.post(
            f"/api/v1/organizations/{org_a_id}/members",
            json={"email": viewer_email, "role": "VIEWER"},
            headers=CSRF_HEADERS,
        )
        assert add_member.status_code == 201, add_member.text

        # Register Org B owner and provision wrong worker in Org B.
        org_b_id, _, _ = await _create_org_project_revision(org_b_ac)
        wrong_wk_res = await org_b_ac.post(
            "/api/v1/workers/provision",
            json={
                "organization_id": org_b_id,
                "name": f"wk-wrong-{uuid.uuid4().hex[:6]}",
                "hostname": "other-host",
            },
            headers=CSRF_HEADERS,
        )
        assert wrong_wk_res.status_code == 201, wrong_wk_res.text
        wrong_worker_token = str(wrong_wk_res.json()["worker_token"])

        # Org B user rejected 403 before put_object.
        res_org_b = await _upload_file(org_b_ac, rev_a_id, "rtl/hack.sv", b"module h; endmodule\n")
        assert res_org_b.status_code == 403, res_org_b.text

        # Org A VIEWER rejected 403 before put_object.
        res_viewer = await _upload_file(
            viewer_ac, rev_a_id, "rtl/view.sv", b"module v; endmodule\n"
        )
        assert res_viewer.status_code == 403, res_viewer.text

        # Path traversal rejected 400 INVALID_FILE_PATH before put_object.
        res_trav = await _upload_file(owner_ac, rev_a_id, "../evil.v", b"module e; endmodule\n")
        assert res_trav.status_code == 400, res_trav.text
        assert res_trav.json()["error"]["code"] == "INVALID_FILE_PATH"

        # Oversized file rejected 413 FILE_TOO_LARGE before put_object.
        res_big = await _upload_file(owner_ac, rev_a_id, "rtl/big.bin", b"X" * (max_bytes + 1))
        assert res_big.status_code == 413, res_big.text
        assert res_big.json()["error"]["code"] == "FILE_TOO_LARGE"

        # Empty file rejected 400 EMPTY_FILE before put_object.
        res_empty = await _upload_file(owner_ac, rev_a_id, "rtl/empty.sv", b"")
        assert res_empty.status_code == 400, res_empty.text
        assert res_empty.json()["error"]["code"] == "EMPTY_FILE"

        # Wrong worker rejected 403 before put_object.
        res_wrong_wk = await owner_ac.post(
            f"/api/v1/workers/jobs/{job_id}/artifacts",
            files={"file": ("spoof.json", b'{"spoof":true}', "application/json")},
            data={"artifact_type": "reference_report"},
            headers={"X-Worker-Token": wrong_worker_token},
        )
        assert res_wrong_wk.status_code == 403, res_wrong_wk.text

    assert s3_env.fake_s3.put_calls == []
    assert s3_env.fake_s3.delete_calls == []
