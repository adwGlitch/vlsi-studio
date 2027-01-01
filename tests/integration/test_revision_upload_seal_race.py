"""Integration and PostgreSQL concurrency tests for revision upload vs. sealing races."""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
import uuid
from collections.abc import Callable, Generator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from apps.api.tests.conftest import CSRF_HEADERS, register_and_login
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import Base, build_engine, get_session_factory, reset_db_state
from app.main import create_app
from app.models import AuditLog, DesignRevision, RevisionStatus, SourceFile
from app.routes import files as files_route
from app.routes import projects as projects_route
from app.routes import revisions as revisions_route
from app.services.storage import (
    LocalStorageBackend,
    StorageBackend,
    StoredObject,
    set_storage_override,
)


class TrackingStorageBackend(StorageBackend):
    """Thread-safe wrapper around LocalStorageBackend recording puts/deletes and hooks."""

    def __init__(self, root_dir: Path, bucket: str = "local") -> None:
        self._inner = LocalStorageBackend(root_dir, bucket=bucket)
        self.bucket = bucket
        self._lock = threading.Lock()
        self._put_keys: list[str] = []
        self._deleted_keys: list[str] = []
        self.on_put_bytes: Callable[[str], None] | None = None
        self.fail_delete: bool = False

    def put_bytes(self, key: str, data: bytes, content_type: str) -> StoredObject:
        stored = self._inner.put_bytes(key, data, content_type)
        with self._lock:
            self._put_keys.append(key)
            hook = self.on_put_bytes
        if hook is not None:
            hook(key)
        return stored

    def get_bytes(self, key: str) -> bytes:
        return self._inner.get_bytes(key)

    def delete_object(self, key: str) -> None:
        if self.fail_delete:
            raise RuntimeError("simulated storage delete failure")
        self._inner.delete_object(key)
        with self._lock:
            self._deleted_keys.append(key)

    def delete_object_checked(self, key: str) -> bool:
        if self.fail_delete:
            return False
        deleted = self._inner.delete_object_checked(key)
        if deleted:
            with self._lock:
                self._deleted_keys.append(key)
        return deleted

    def healthcheck(self) -> tuple[bool, str]:
        return self._inner.healthcheck()

    @property
    def put_keys(self) -> list[str]:
        with self._lock:
            return list(self._put_keys)

    @property
    def deleted_keys(self) -> list[str]:
        with self._lock:
            return list(self._deleted_keys)

    @property
    def live_keys(self) -> set[str]:
        with self._lock:
            return set(self._put_keys) - set(self._deleted_keys)

    def disk_file_count(self) -> int:
        return sum(1 for p in self._inner.root_dir.rglob("*") if p.is_file())


def _canonical_manifest_hash(manifest: dict[str, Any]) -> str:
    canonical = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def _clone_client(app: Any, source: TestClient) -> TestClient:
    cloned = TestClient(app)
    for cookie in source.cookies.jar:
        cloned.cookies.set(
            cookie.name,
            cookie.value or "",
            domain=cookie.domain or "",
            path=cookie.path or "/",
        )
    return cloned


def _create_project_and_revision(client: TestClient) -> tuple[str, str, str]:
    suffix = uuid.uuid4().hex[:10]
    register_and_login(client, f"race-{suffix}@vlsi.example.com", "Race Engineer")
    orgs = client.get("/api/v1/organizations").json()["items"]
    org_id = orgs[0]["id"]
    proj = client.post(
        "/api/v1/projects",
        json={"organization_id": org_id, "name": f"Race Test {suffix}"},
        headers=CSRF_HEADERS,
    )
    assert proj.status_code == 201, proj.text
    project_id = proj.json()["id"]

    rev = client.post(
        f"/api/v1/projects/{project_id}/revisions",
        json={"label": "rev-race"},
        headers=CSRF_HEADERS,
    )
    assert rev.status_code == 201, rev.text
    return org_id, project_id, rev.json()["id"]


def _upload(client: TestClient, rev_id: str, rel_path: str, payload: bytes) -> Any:
    filename = rel_path.rsplit("/", 1)[-1]
    return client.post(
        f"/api/v1/revisions/{rev_id}/files",
        files={"file": (filename, payload, "text/plain")},
        data={"relative_path": rel_path},
        headers=CSRF_HEADERS,
    )


def _assert_manifest_matches_db(rev_id: str, storage: TrackingStorageBackend) -> list[SourceFile]:
    db = get_session_factory()()
    try:
        rev = db.get(DesignRevision, uuid.UUID(rev_id))
        assert rev is not None
        assert rev.status == RevisionStatus.SEALED
        assert rev.manifest_hash is not None
        manifest = rev.manifest_json
        assert rev.manifest_hash == _canonical_manifest_hash(manifest)

        db_files = (
            db.execute(
                select(SourceFile)
                .where(SourceFile.revision_id == rev.id)
                .order_by(SourceFile.relative_path.asc())
            )
            .scalars()
            .all()
        )
        manifest_files = manifest["files"]
        assert isinstance(manifest_files, list)
        assert manifest["file_count"] == len(db_files)
        assert manifest["total_bytes"] == sum(sf.size_bytes for sf in db_files)
        assert {sf.relative_path for sf in db_files} == {f["relative_path"] for f in manifest_files}

        by_path = {f["relative_path"]: f for f in manifest_files}
        for sf in db_files:
            entry = by_path[sf.relative_path]
            assert entry["file_id"] == str(sf.id)
            assert entry["file_kind"] == sf.file_kind
            assert entry["size_bytes"] == sf.size_bytes
            assert entry["sha256_hash"] == sf.sha256_hash

        assert storage.live_keys == {sf.storage_key for sf in db_files}
        assert storage.disk_file_count() == len(db_files)
        return list(db_files)
    finally:
        db.close()


@pytest.mark.integration
def test_upload_before_seal_included_in_manifest(
    isolated_env: dict[str, object], tmp_path: Path
) -> None:
    storage = TrackingStorageBackend(tmp_path / "tracked_storage")
    set_storage_override(storage)
    app = isolated_env["app"]

    with TestClient(app) as client:  # type: ignore[arg-type]
        _, _, rev_id = _create_project_and_revision(client)
        payload = b"module alu(input logic a, output logic y); assign y = ~a; endmodule\n"
        up = _upload(client, rev_id, "rtl/alu.sv", payload)
        assert up.status_code == 201, up.text

        seal = client.post(f"/api/v1/revisions/{rev_id}/seal", headers=CSRF_HEADERS)
        assert seal.status_code == 200, seal.text

        db_files = _assert_manifest_matches_db(rev_id, storage)
        assert [sf.relative_path for sf in db_files] == ["rtl/alu.sv"]


@pytest.mark.integration
def test_seal_before_upload_returns_409_without_blob(
    isolated_env: dict[str, object], tmp_path: Path
) -> None:
    storage = TrackingStorageBackend(tmp_path / "tracked_storage")
    set_storage_override(storage)
    app = isolated_env["app"]

    with TestClient(app) as client:  # type: ignore[arg-type]
        _, _, rev_id = _create_project_and_revision(client)
        seal = client.post(f"/api/v1/revisions/{rev_id}/seal", headers=CSRF_HEADERS)
        assert seal.status_code == 200, seal.text

        up = _upload(client, rev_id, "rtl/late.sv", b"module late; endmodule\n")
        assert up.status_code == 409
        assert up.json()["error"]["code"] == "REVISION_IMMUTABLE"
        assert storage.put_keys == []
        assert storage.deleted_keys == []
        assert _assert_manifest_matches_db(rev_id, storage) == []


@pytest.mark.integration
def test_upload_seal_race_during_put_bytes_rolls_back_and_deletes_blob(
    isolated_env: dict[str, object], tmp_path: Path
) -> None:
    storage = TrackingStorageBackend(tmp_path / "tracked_storage")
    set_storage_override(storage)
    app = isolated_env["app"]

    with TestClient(app) as client:  # type: ignore[arg-type]
        _, _, rev_id = _create_project_and_revision(client)
        first = _upload(client, rev_id, "rtl/initial.sv", b"module initial_m; endmodule\n")
        assert first.status_code == 201, first.text

        seal_results: list[int] = []

        def seal_mid_upload(_key: str) -> None:
            storage.on_put_bytes = None
            with _clone_client(app, client) as sealer:
                res = sealer.post(f"/api/v1/revisions/{rev_id}/seal", headers=CSRF_HEADERS)
                seal_results.append(res.status_code)

        storage.on_put_bytes = seal_mid_upload
        raced = _upload(client, rev_id, "rtl/raced.sv", b"module raced_m; endmodule\n")

        assert seal_results == [200]
        assert raced.status_code == 409
        assert raced.json()["error"]["code"] == "REVISION_IMMUTABLE"
        assert len(storage.put_keys) == 2
        assert len(storage.deleted_keys) == 1
        assert storage.deleted_keys[0] == storage.put_keys[1]

        db_files = _assert_manifest_matches_db(rev_id, storage)
        assert [sf.relative_path for sf in db_files] == ["rtl/initial.sv"]


@pytest.mark.integration
def test_concurrent_distinct_and_duplicate_upload_race_cleanup(
    isolated_env: dict[str, object], tmp_path: Path
) -> None:
    storage = TrackingStorageBackend(tmp_path / "tracked_storage")
    set_storage_override(storage)
    app = isolated_env["app"]

    with TestClient(app) as client:  # type: ignore[arg-type]
        _, _, rev_id = _create_project_and_revision(client)
        interleaved: list[tuple[str, int]] = []

        def interleave_other_uploads(_key: str) -> None:
            storage.on_put_bytes = None
            with _clone_client(app, client) as other:
                # Distinct files win while the outer upload is mid-put_bytes
                for path in ("rtl/distinct_a.sv", "rtl/distinct_b.sv"):
                    body = f"module {path[-4:-3]}; endmodule\n".encode()
                    res = _upload(other, rev_id, path, body)
                    interleaved.append((path, res.status_code))
                # Duplicate of the outer upload's path wins first
                dup = _upload(other, rev_id, "rtl/shared.sv", b"module winner; endmodule\n")
                interleaved.append(("rtl/shared.sv", dup.status_code))

        storage.on_put_bytes = interleave_other_uploads
        loser = _upload(client, rev_id, "rtl/shared.sv", b"module loser; endmodule\n")

        assert loser.status_code == 409
        assert loser.json()["error"]["code"] == "DUPLICATE_FILE_PATH"
        assert interleaved == [
            ("rtl/distinct_a.sv", 201),
            ("rtl/distinct_b.sv", 201),
            ("rtl/shared.sv", 201),
        ]
        # 4 puts total (loser + 2 distinct + winner); loser's blob was deleted
        assert len(storage.put_keys) == 4
        assert storage.deleted_keys == [storage.put_keys[0]]

        seal = client.post(f"/api/v1/revisions/{rev_id}/seal", headers=CSRF_HEADERS)
        assert seal.status_code == 200, seal.text
        db_files = _assert_manifest_matches_db(rev_id, storage)
        assert [sf.relative_path for sf in db_files] == [
            "rtl/distinct_a.sv",
            "rtl/distinct_b.sv",
            "rtl/shared.sv",
        ]


@pytest.mark.integration
def test_failed_commit_after_put_bytes_rolls_back_and_deletes_blob(
    isolated_env: dict[str, object], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = TrackingStorageBackend(tmp_path / "tracked_storage")
    set_storage_override(storage)
    app = isolated_env["app"]

    original_commit = Session.commit

    def fail_source_file_commit(self: Session) -> None:
        if any(isinstance(obj, SourceFile) for obj in self.new):
            raise RuntimeError("simulated database commit failure")
        original_commit(self)

    with TestClient(app, raise_server_exceptions=False) as client:  # type: ignore[arg-type]
        _, _, rev_id = _create_project_and_revision(client)
        monkeypatch.setattr(Session, "commit", fail_source_file_commit)

        res = _upload(client, rev_id, "rtl/fail.sv", b"module fail; endmodule\n")
        assert res.status_code == 500

        monkeypatch.setattr(Session, "commit", original_commit)
        assert len(storage.put_keys) == 1
        assert storage.deleted_keys == storage.put_keys
        assert storage.disk_file_count() == 0

        seal = client.post(f"/api/v1/revisions/{rev_id}/seal", headers=CSRF_HEADERS)
        assert seal.status_code == 200
        assert _assert_manifest_matches_db(rev_id, storage) == []


@pytest.mark.integration
def test_integrity_error_after_put_bytes_returns_409_and_deletes_blob(
    isolated_env: dict[str, object], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = TrackingStorageBackend(tmp_path / "tracked_storage")
    set_storage_override(storage)
    app = isolated_env["app"]

    original_commit = Session.commit

    def raise_integrity_on_source_file(self: Session) -> None:
        if any(isinstance(obj, SourceFile) for obj in self.new):
            raise IntegrityError(
                "INSERT INTO source_files ...",
                {},
                Exception(
                    "UNIQUE constraint failed: source_files.revision_id, source_files.relative_path"
                ),
            )
        original_commit(self)

    with TestClient(app) as client:  # type: ignore[arg-type]
        _, _, rev_id = _create_project_and_revision(client)
        monkeypatch.setattr(Session, "commit", raise_integrity_on_source_file)

        res = _upload(client, rev_id, "rtl/dup_race.sv", b"module dup; endmodule\n")
        assert res.status_code == 409
        assert res.json()["error"]["code"] == "DUPLICATE_FILE_PATH"
        assert len(storage.put_keys) == 1
        assert storage.deleted_keys == storage.put_keys
        assert storage.disk_file_count() == 0


@pytest.mark.integration
def test_unrelated_integrity_error_is_not_misclassified_as_duplicate(
    isolated_env: dict[str, object], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = TrackingStorageBackend(tmp_path / "tracked_storage")
    set_storage_override(storage)
    app = isolated_env["app"]

    original_commit = Session.commit

    def raise_fk_integrity(self: Session) -> None:
        if any(isinstance(obj, SourceFile) for obj in self.new):
            raise IntegrityError(
                "INSERT INTO source_files ...",
                {},
                Exception("FOREIGN KEY constraint failed"),
            )
        original_commit(self)

    with TestClient(app, raise_server_exceptions=False) as client:  # type: ignore[arg-type]
        _, _, rev_id = _create_project_and_revision(client)
        monkeypatch.setattr(Session, "commit", raise_fk_integrity)

        res = _upload(client, rev_id, "rtl/fk_fail.sv", b"module fk; endmodule\n")
        assert res.status_code == 500
        assert len(storage.put_keys) == 1
        assert storage.deleted_keys == storage.put_keys
        assert storage.disk_file_count() == 0


@pytest.mark.integration
def test_delete_object_failure_does_not_mask_409(
    isolated_env: dict[str, object], tmp_path: Path
) -> None:
    storage = TrackingStorageBackend(tmp_path / "tracked_storage")
    set_storage_override(storage)
    app = isolated_env["app"]

    with TestClient(app) as client:  # type: ignore[arg-type]
        _, _, rev_id = _create_project_and_revision(client)

        def seal_and_break_delete(_key: str) -> None:
            storage.on_put_bytes = None
            storage.fail_delete = True
            with _clone_client(app, client) as sealer:
                seal_res = sealer.post(f"/api/v1/revisions/{rev_id}/seal", headers=CSRF_HEADERS)
                assert seal_res.status_code == 200

        storage.on_put_bytes = seal_and_break_delete
        res = _upload(client, rev_id, "rtl/masked.sv", b"module masked; endmodule\n")
        assert res.status_code == 409
        assert res.json()["error"]["code"] == "REVISION_IMMUTABLE"


@pytest.fixture()
def pg_env(tmp_path: Path) -> Generator[dict[str, Any], None, None]:
    pg_url = os.environ.get("VLSI_TEST_POSTGRES_URL")
    if not pg_url:
        pytest.skip("VLSI_TEST_POSTGRES_URL not set")

    prev_db_url = os.environ.get("VLSI_DATABASE_URL")
    os.environ["VLSI_DATABASE_URL"] = pg_url
    get_settings.cache_clear()

    engine = build_engine(pg_url)
    Base.metadata.create_all(bind=engine)
    reset_db_state(engine)
    storage = TrackingStorageBackend(tmp_path / "pg_storage")
    set_storage_override(storage)
    app = create_app()
    try:
        yield {"app": app, "engine": engine, "storage": storage}
    finally:
        set_storage_override(None)
        reset_db_state(None)
        engine.dispose()
        if prev_db_url is None:
            os.environ.pop("VLSI_DATABASE_URL", None)
        else:
            os.environ["VLSI_DATABASE_URL"] = prev_db_url
        get_settings.cache_clear()


def _wait_for_pg_lock_waiter(engine: Any, timeout: float = 3.0) -> tuple[bool, list[str]]:
    """Wait until a PostgreSQL backend blocks on a design_revisions row lock.

    Uses pg_locks directly (rather than pg_stat_activity.query text, which can be
    empty or stale under psycopg3 prepared/extended protocol).
    """
    deadline = time.monotonic() + timeout
    query = text(
        "SELECT count(*) "
        "FROM pg_locks waiter "
        "JOIN pg_locks rel_lock ON rel_lock.pid = waiter.pid "
        "WHERE waiter.granted = false "
        "AND waiter.locktype IN ('transactionid', 'tuple') "
        "AND rel_lock.locktype = 'relation' "
        "AND rel_lock.relation = 'design_revisions'::regclass "
        "AND rel_lock.mode = 'RowShareLock' "
        "AND rel_lock.granted = true "
        "AND coalesce(array_length(pg_blocking_pids(waiter.pid), 1), 0) > 0"
    )
    snap_q = text(
        "SELECT pid, state, wait_event_type, wait_event, pg_blocking_pids(pid), "
        "left(query, 160) FROM pg_stat_activity WHERE datname = current_database()"
    )
    with engine.connect() as conn:
        while time.monotonic() < deadline:
            if (conn.execute(query).scalar_one() or 0) > 0:
                return True, []
            time.sleep(0.05)
        rows = [str(tuple(r)) for r in conn.execute(snap_q).all()]
    return False, rows


@pytest.mark.postgres
def test_pg_upload_blocks_on_seal_lock_then_fails_409(
    pg_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    app = pg_env["app"]
    engine = pg_env["engine"]
    storage: TrackingStorageBackend = pg_env["storage"]

    with TestClient(app) as client:
        _, _, rev_id = _create_project_and_revision(client)
        seal_locked = threading.Event()
        release_seal = threading.Event()
        upload_put_done = threading.Event()

        orig_compute = revisions_route._compute_manifest

        def paused_compute(db: Session, rev: DesignRevision) -> tuple[dict[str, object], str]:
            if str(rev.id) == rev_id:
                seal_locked.set()
                assert release_seal.wait(timeout=10)
            return orig_compute(db, rev)

        def mark_put(_key: str) -> None:
            upload_put_done.set()

        monkeypatch.setattr(revisions_route, "_compute_manifest", paused_compute)
        storage.on_put_bytes = mark_put

        def run_seal() -> Any:
            with _clone_client(app, client) as c:
                return c.post(f"/api/v1/revisions/{rev_id}/seal", headers=CSRF_HEADERS)

        def run_upload() -> Any:
            with _clone_client(app, client) as c:
                return _upload(c, rev_id, "rtl/blocked.sv", b"module blocked; endmodule\n")

        with ThreadPoolExecutor(max_workers=2) as pool:
            seal_future = pool.submit(run_seal)
            try:
                assert seal_locked.wait(timeout=5)

                upload_future = pool.submit(run_upload)
                assert upload_put_done.wait(timeout=5)

                ok, snap = _wait_for_pg_lock_waiter(engine, timeout=3.0)
                assert ok, f"upload_done={upload_future.done()} pg={snap}"
                assert not upload_future.done()
            finally:
                release_seal.set()
            seal_res = seal_future.result(timeout=10)
            upload_res = upload_future.result(timeout=10)

        assert seal_res.status_code == 200, seal_res.text
        assert upload_res.status_code == 409, upload_res.text
        assert upload_res.json()["error"]["code"] == "REVISION_IMMUTABLE"
        assert len(storage.put_keys) == 1
        assert storage.deleted_keys == storage.put_keys
        assert _assert_manifest_matches_db(rev_id, storage) == []


@pytest.mark.postgres
def test_pg_seal_blocks_on_upload_lock_then_includes_file(
    pg_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    app = pg_env["app"]
    engine = pg_env["engine"]
    storage: TrackingStorageBackend = pg_env["storage"]

    with TestClient(app) as client:
        _, _, rev_id = _create_project_and_revision(client)
        upload_locked = threading.Event()
        release_upload = threading.Event()

        orig_audit = files_route.record_audit_log

        def paused_audit(db: Session, **kwargs: Any) -> Any:
            if kwargs.get("action") == "file.upload":
                upload_locked.set()
                assert release_upload.wait(timeout=10)
            return orig_audit(db, **kwargs)

        monkeypatch.setattr(files_route, "record_audit_log", paused_audit)

        def run_upload() -> Any:
            with _clone_client(app, client) as c:
                return _upload(c, rev_id, "rtl/included.sv", b"module included; endmodule\n")

        def run_seal() -> Any:
            with _clone_client(app, client) as c:
                return c.post(f"/api/v1/revisions/{rev_id}/seal", headers=CSRF_HEADERS)

        with ThreadPoolExecutor(max_workers=2) as pool:
            upload_future = pool.submit(run_upload)
            try:
                assert upload_locked.wait(timeout=5)

                seal_future = pool.submit(run_seal)
                ok, snap = _wait_for_pg_lock_waiter(engine, timeout=3.0)
                if not ok:
                    done = seal_future.done()
                    extra = (
                        repr(seal_future.exception())
                        if done and seal_future.exception() is not None
                        else (
                            f"status={seal_future.result().status_code} "
                            f"body={seal_future.result().text[:120]}"
                            if done
                            else "pending"
                        )
                    )
                    raise AssertionError(f"seal_done={done} extra={extra} pg={snap}")
                assert not seal_future.done()
            finally:
                release_upload.set()
            upload_res = upload_future.result(timeout=10)
            seal_res = seal_future.result(timeout=10)

        assert upload_res.status_code == 201, upload_res.text
        assert seal_res.status_code == 200, seal_res.text
        db_files = _assert_manifest_matches_db(rev_id, storage)
        assert [sf.relative_path for sf in db_files] == ["rtl/included.sv"]


@pytest.mark.postgres
def test_pg_concurrent_distinct_uploads_and_seal_invariant(pg_env: dict[str, Any]) -> None:
    app = pg_env["app"]
    storage: TrackingStorageBackend = pg_env["storage"]

    with TestClient(app) as client:
        _, _, rev_id = _create_project_and_revision(client)
        paths = [f"rtl/m{i}.sv" for i in range(5)] + ["rtl/m0.sv"]
        barrier = threading.Barrier(len(paths) + 1)

        def upload_worker(idx: int, rel_path: str) -> tuple[str, int, str | None]:
            with _clone_client(app, client) as c:
                barrier.wait(timeout=10)
                res = _upload(c, rev_id, rel_path, f"module m_{idx}; endmodule\n".encode())
                code = res.json()["error"]["code"] if res.status_code != 201 else None
                return rel_path, res.status_code, code

        def seal_worker() -> int:
            with _clone_client(app, client) as c:
                barrier.wait(timeout=10)
                res = c.post(f"/api/v1/revisions/{rev_id}/seal", headers=CSRF_HEADERS)
                return res.status_code

        with ThreadPoolExecutor(max_workers=len(paths) + 1) as pool:
            upload_futures = [pool.submit(upload_worker, i, p) for i, p in enumerate(paths)]
            seal_future = pool.submit(seal_worker)
            upload_results = [f.result(timeout=15) for f in upload_futures]
            seal_status = seal_future.result(timeout=15)

        assert seal_status == 200
        m0_statuses = [status for p, status, _ in upload_results if p == "rtl/m0.sv"]
        assert m0_statuses.count(201) <= 1
        for _path, status_code, error_code in upload_results:
            assert status_code in (201, 409)
            if status_code == 409:
                assert error_code in ("REVISION_IMMUTABLE", "DUPLICATE_FILE_PATH")

        _assert_manifest_matches_db(rev_id, storage)


def _wait_for_pg_relation_lock_waiter(
    engine: Any, relation_name: str, timeout: float = 3.0
) -> tuple[bool, list[str]]:
    """Wait until a PostgreSQL backend blocks on a row lock on the given table."""
    deadline = time.monotonic() + timeout
    query = text(
        "SELECT count(*) "
        "FROM pg_locks waiter "
        "JOIN pg_locks rel_lock ON rel_lock.pid = waiter.pid "
        "WHERE waiter.granted = false "
        "AND waiter.locktype IN ('transactionid', 'tuple') "
        "AND rel_lock.locktype = 'relation' "
        "AND rel_lock.relation = CAST(:rel AS regclass) "
        "AND rel_lock.mode = 'RowShareLock' "
        "AND rel_lock.granted = true "
        "AND coalesce(array_length(pg_blocking_pids(waiter.pid), 1), 0) > 0"
    )
    snap_q = text(
        "SELECT pid, state, wait_event_type, wait_event, pg_blocking_pids(pid), "
        "left(query, 160) FROM pg_stat_activity WHERE datname = current_database()"
    )
    with engine.connect() as conn:
        while time.monotonic() < deadline:
            if (conn.execute(query, {"rel": relation_name}).scalar_one() or 0) > 0:
                return True, []
            time.sleep(0.05)
        rows = [str(tuple(r)) for r in conn.execute(snap_q).all()]
    return False, rows


@pytest.mark.postgres
def test_pg_upload_vs_delete_project_delete_wins_no_deadlock(
    pg_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    app = pg_env["app"]
    engine = pg_env["engine"]
    storage: TrackingStorageBackend = pg_env["storage"]

    with TestClient(app) as client:
        _, project_id, rev_id = _create_project_and_revision(client)
        delete_locked = threading.Event()
        release_delete = threading.Event()
        upload_put_done = threading.Event()

        orig_audit = projects_route.record_audit_log

        def paused_project_audit(db: Session, **kwargs: Any) -> Any:
            if kwargs.get("action") == "project.delete":
                delete_locked.set()
                assert release_delete.wait(timeout=10)
            return orig_audit(db, **kwargs)

        def mark_put(_key: str) -> None:
            upload_put_done.set()

        monkeypatch.setattr(projects_route, "record_audit_log", paused_project_audit)
        storage.on_put_bytes = mark_put

        def run_delete() -> Any:
            with _clone_client(app, client) as c:
                return c.delete(f"/api/v1/projects/{project_id}", headers=CSRF_HEADERS)

        def run_upload() -> Any:
            with _clone_client(app, client) as c:
                return _upload(c, rev_id, "rtl/raced_delete.sv", b"module raced; endmodule\n")

        with ThreadPoolExecutor(max_workers=2) as pool:
            delete_future = pool.submit(run_delete)
            try:
                assert delete_locked.wait(timeout=5)
                upload_future = pool.submit(run_upload)
                assert upload_put_done.wait(timeout=5)

                ok, snap = _wait_for_pg_relation_lock_waiter(engine, "projects", timeout=3.0)
                assert ok, f"upload_done={upload_future.done()} pg={snap}"
                assert not upload_future.done()
            finally:
                release_delete.set()
            delete_res = delete_future.result(timeout=10)
            upload_res = upload_future.result(timeout=10)

        assert delete_res.status_code == 204, delete_res.text
        assert upload_res.status_code == 404, upload_res.text
        assert upload_res.json()["error"]["code"] == "PROJECT_NOT_FOUND"
        assert storage.live_keys == set()
        assert storage.disk_file_count() == 0

        db = get_session_factory()()
        try:
            pid = uuid.UUID(project_id)
            assert db.execute(select(SourceFile).where(SourceFile.project_id == pid)).all() == []
        finally:
            db.close()


@pytest.mark.postgres
def test_pg_upload_vs_delete_project_upload_wins_cleans_blob(
    pg_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    app = pg_env["app"]
    engine = pg_env["engine"]
    storage: TrackingStorageBackend = pg_env["storage"]

    with TestClient(app) as client:
        _, project_id, rev_id = _create_project_and_revision(client)
        upload_locked = threading.Event()
        release_upload = threading.Event()

        orig_audit = files_route.record_audit_log

        def paused_upload_audit(db: Session, **kwargs: Any) -> Any:
            if kwargs.get("action") == "file.upload":
                upload_locked.set()
                assert release_upload.wait(timeout=10)
            return orig_audit(db, **kwargs)

        monkeypatch.setattr(files_route, "record_audit_log", paused_upload_audit)

        def run_upload() -> Any:
            with _clone_client(app, client) as c:
                return _upload(c, rev_id, "rtl/before_delete.sv", b"module bd; endmodule\n")

        def run_delete() -> Any:
            with _clone_client(app, client) as c:
                return c.delete(f"/api/v1/projects/{project_id}", headers=CSRF_HEADERS)

        with ThreadPoolExecutor(max_workers=2) as pool:
            upload_future = pool.submit(run_upload)
            try:
                assert upload_locked.wait(timeout=5)
                delete_future = pool.submit(run_delete)

                ok, snap = _wait_for_pg_relation_lock_waiter(engine, "projects", timeout=3.0)
                assert ok, f"delete_done={delete_future.done()} pg={snap}"
                assert not delete_future.done()
            finally:
                release_upload.set()
            upload_res = upload_future.result(timeout=10)
            delete_res = delete_future.result(timeout=10)

        assert upload_res.status_code == 201, upload_res.text
        assert delete_res.status_code == 204, delete_res.text
        assert len(storage.put_keys) == 1
        assert storage.deleted_keys == storage.put_keys
        assert storage.live_keys == set()
        assert storage.disk_file_count() == 0

        db = get_session_factory()()
        try:
            pid = uuid.UUID(project_id)
            assert db.execute(select(SourceFile).where(SourceFile.project_id == pid)).all() == []
            completed = (
                db.execute(
                    select(AuditLog).where(
                        AuditLog.action == "project.storage_cleanup_completed",
                        AuditLog.resource_id == project_id,
                    )
                )
                .scalars()
                .all()
            )
            assert len(completed) == 1
            assert completed[0].details_json["deleted_count"] == 1
        finally:
            db.close()


@pytest.mark.integration
def test_silent_delete_object_false_does_not_mask_409(
    isolated_env: dict[str, object], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = TrackingStorageBackend(tmp_path / "tracked_storage")
    set_storage_override(storage)
    app = isolated_env["app"]

    with TestClient(app) as client:  # type: ignore[arg-type]
        _, _, rev_id = _create_project_and_revision(client)

        def seal_and_silent_delete_false(_key: str) -> None:
            storage.on_put_bytes = None
            monkeypatch.setattr(storage, "delete_object", lambda _k: False)
            with _clone_client(app, client) as sealer:
                seal_res = sealer.post(f"/api/v1/revisions/{rev_id}/seal", headers=CSRF_HEADERS)
                assert seal_res.status_code == 200

        storage.on_put_bytes = seal_and_silent_delete_false
        res = _upload(client, rev_id, "rtl/silent_false.sv", b"module sf; endmodule\n")
        assert res.status_code == 409
        assert res.json()["error"]["code"] == "REVISION_IMMUTABLE"


@pytest.mark.postgres
def test_pg_concurrent_duplicate_upload_only_race(pg_env: dict[str, Any]) -> None:
    app = pg_env["app"]
    storage: TrackingStorageBackend = pg_env["storage"]

    with TestClient(app) as client:
        _, _, rev_id = _create_project_and_revision(client)
        barrier = threading.Barrier(2)

        def run_dup(idx: int) -> tuple[int, str | None]:
            with _clone_client(app, client) as c:
                barrier.wait(timeout=10)
                res = _upload(c, rev_id, "rtl/dup_only.sv", f"module d_{idx}; endmodule\n".encode())
                code = res.json()["error"]["code"] if res.status_code != 201 else None
                return res.status_code, code

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(run_dup, range(2)))

        statuses = sorted(status for status, _ in results)
        assert statuses == [201, 409], results
        err_codes = [code for status, code in results if status == 409]
        assert err_codes == ["DUPLICATE_FILE_PATH"]
        assert len(storage.put_keys) == 2
        assert len(storage.deleted_keys) == 1
        assert len(storage.live_keys) == 1
        assert storage.disk_file_count() == 1

        db = get_session_factory()()
        try:
            rows = (
                db.execute(select(SourceFile).where(SourceFile.revision_id == uuid.UUID(rev_id)))
                .scalars()
                .all()
            )
            assert len(rows) == 1
            assert rows[0].relative_path == "rtl/dup_only.sv"
            assert {rows[0].storage_key} == storage.live_keys
        finally:
            db.close()


@pytest.mark.postgres
@pytest.mark.parametrize(
    ("case", "expected_status"),
    [
        ("source_file_dup", 409),
        ("unrelated_unique", 500),
    ],
)
def test_pg_db_unique_violation_after_put_bytes_constraint_classification(
    pg_env: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    case: str,
    expected_status: int,
) -> None:
    app = pg_env["app"]
    storage: TrackingStorageBackend = pg_env["storage"]

    with TestClient(app, raise_server_exceptions=False) as client:
        _, project_id, rev_id = _create_project_and_revision(client)
        orig_audit = files_route.record_audit_log
        injected = False

        def inject_unique_row(db: Session, **kwargs: Any) -> Any:
            nonlocal injected
            if kwargs.get("action") == "file.upload" and not injected:
                injected = True
                # autoflush=False: raw SQL row commits into the open tx before ORM sf flushes,
                # triggering a genuine psycopg3 UniqueViolation (sqlstate 23505) on db.commit().
                if case == "source_file_dup":
                    rel_path = "rtl/pg_unique.sv"
                    key = f"orgs/dup/{uuid.uuid4().hex}"
                else:
                    rel_path = "rtl/other_path.sv"
                    key = storage.put_keys[0]
                db.execute(
                    text(
                        "INSERT INTO source_files "
                        "(id, revision_id, project_id, relative_path, file_kind, content_type, "
                        "size_bytes, sha256_hash, storage_bucket, storage_key, uploaded_by, "
                        "created_at) "
                        "VALUES (:id, :rev_id, :proj_id, :rel_path, 'rtl', 'text/plain', "
                        "1, :sha, 'local', :key, :uid, now())"
                    ),
                    {
                        "id": uuid.uuid4(),
                        "rev_id": uuid.UUID(rev_id),
                        "proj_id": uuid.UUID(project_id),
                        "rel_path": rel_path,
                        "sha": "0" * 64,
                        "key": key,
                        "uid": kwargs["actor_user_id"],
                    },
                )
            return orig_audit(db, **kwargs)

        monkeypatch.setattr(files_route, "record_audit_log", inject_unique_row)
        res = _upload(client, rev_id, "rtl/pg_unique.sv", b"module pgu; endmodule\n")

        assert injected is True
        assert res.status_code == expected_status, res.text
        if expected_status == 409:
            assert res.json()["error"]["code"] == "DUPLICATE_FILE_PATH"
        else:
            assert "DUPLICATE_FILE_PATH" not in res.text
        assert len(storage.put_keys) == 1
        assert storage.deleted_keys == storage.put_keys
        assert storage.disk_file_count() == 0


@pytest.mark.postgres
def test_pg_seal_vs_delete_project_seal_wins_409(
    pg_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    app = pg_env["app"]
    engine = pg_env["engine"]
    storage: TrackingStorageBackend = pg_env["storage"]

    with TestClient(app) as client:
        _, project_id, rev_id = _create_project_and_revision(client)
        up = _upload(client, rev_id, "rtl/keep_sealed.sv", b"module ks; endmodule\n")
        assert up.status_code == 201, up.text

        seal_locked = threading.Event()
        release_seal = threading.Event()
        orig_compute = revisions_route._compute_manifest

        def paused_compute(db: Session, rev: DesignRevision) -> tuple[dict[str, object], str]:
            if str(rev.id) == rev_id:
                seal_locked.set()
                assert release_seal.wait(timeout=10)
            return orig_compute(db, rev)

        monkeypatch.setattr(revisions_route, "_compute_manifest", paused_compute)

        def run_seal() -> Any:
            with _clone_client(app, client) as c:
                return c.post(f"/api/v1/revisions/{rev_id}/seal", headers=CSRF_HEADERS)

        def run_delete() -> Any:
            with _clone_client(app, client) as c:
                return c.delete(f"/api/v1/projects/{project_id}", headers=CSRF_HEADERS)

        with ThreadPoolExecutor(max_workers=2) as pool:
            seal_future = pool.submit(run_seal)
            try:
                assert seal_locked.wait(timeout=5)
                delete_future = pool.submit(run_delete)
                ok, snap = _wait_for_pg_relation_lock_waiter(engine, "projects", timeout=3.0)
                assert ok, f"delete_done={delete_future.done()} pg={snap}"
                assert not delete_future.done()
            finally:
                release_seal.set()
            seal_res = seal_future.result(timeout=10)
            delete_res = delete_future.result(timeout=10)

        assert seal_res.status_code == 200, seal_res.text
        assert delete_res.status_code == 409, delete_res.text
        assert delete_res.json()["error"]["code"] == "PROJECT_HAS_IMMUTABLE_HISTORY"
        db_files = _assert_manifest_matches_db(rev_id, storage)
        assert [sf.relative_path for sf in db_files] == ["rtl/keep_sealed.sv"]


@pytest.mark.postgres
def test_pg_seal_vs_delete_project_delete_wins_404(
    pg_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    app = pg_env["app"]
    engine = pg_env["engine"]
    storage: TrackingStorageBackend = pg_env["storage"]

    with TestClient(app) as client:
        _, project_id, rev_id = _create_project_and_revision(client)
        up = _upload(client, rev_id, "rtl/gone.sv", b"module gone; endmodule\n")
        assert up.status_code == 201, up.text

        delete_locked = threading.Event()
        release_delete = threading.Event()
        orig_audit = projects_route.record_audit_log

        def paused_delete_audit(db: Session, **kwargs: Any) -> Any:
            if kwargs.get("action") == "project.delete":
                delete_locked.set()
                assert release_delete.wait(timeout=10)
            return orig_audit(db, **kwargs)

        monkeypatch.setattr(projects_route, "record_audit_log", paused_delete_audit)

        def run_delete() -> Any:
            with _clone_client(app, client) as c:
                return c.delete(f"/api/v1/projects/{project_id}", headers=CSRF_HEADERS)

        def run_seal() -> Any:
            with _clone_client(app, client) as c:
                return c.post(f"/api/v1/revisions/{rev_id}/seal", headers=CSRF_HEADERS)

        with ThreadPoolExecutor(max_workers=2) as pool:
            delete_future = pool.submit(run_delete)
            try:
                assert delete_locked.wait(timeout=5)
                seal_future = pool.submit(run_seal)
                ok, snap = _wait_for_pg_relation_lock_waiter(engine, "projects", timeout=3.0)
                assert ok, f"seal_done={seal_future.done()} pg={snap}"
                assert not seal_future.done()
            finally:
                release_delete.set()
            delete_res = delete_future.result(timeout=10)
            seal_res = seal_future.result(timeout=10)

        assert delete_res.status_code == 204, delete_res.text
        assert seal_res.status_code == 404, seal_res.text
        assert storage.live_keys == set()
        assert storage.disk_file_count() == 0
