"""Integration and unit tests for durable project-deletion storage cleanup."""

from __future__ import annotations

import logging
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from apps.api.tests.conftest import CSRF_HEADERS, register_and_login
from botocore.exceptions import BotoCoreError, ClientError
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_session_factory, utcnow
from app.models import (
    Artifact,
    AuditLog,
    AuditStatus,
    DesignRevision,
    EdaJob,
    JobType,
    Project,
    SourceFile,
    User,
)
from app.services.audit import record_audit_log
from app.services.storage import (
    LocalStorageBackend,
    S3StorageBackend,
    StorageBackend,
    StoredObject,
    build_artifact_storage_key,
    set_storage_override,
)
from app.services.storage_cleanup import (
    CLEANUP_COMPLETED_ACTION,
    CLEANUP_FAILED_ACTION,
    CLEANUP_PENDING_ACTION,
    delete_storage_keys,
    record_cleanup_result,
    replay_pending_storage_cleanups,
)


class FaultyLocalStorageBackend(StorageBackend):
    """LocalStorageBackend wrapper allowing deterministic per-key delete failures."""

    def __init__(self, root_dir: Path, bucket: str = "local") -> None:
        self._inner = LocalStorageBackend(root_dir, bucket=bucket)
        self.bucket = bucket
        self.failing_keys: set[str] = set()
        self.deleted_keys: list[str] = []

    def put_bytes(self, key: str, data: bytes, content_type: str) -> StoredObject:
        return self._inner.put_bytes(key, data, content_type)

    def get_bytes(self, key: str) -> bytes:
        return self._inner.get_bytes(key)

    def delete_object(self, key: str) -> None:
        self.delete_object_checked(key)

    def delete_object_checked(self, key: str) -> bool:
        if key in self.failing_keys:
            return False
        ok = self._inner.delete_object_checked(key)
        if ok:
            self.deleted_keys.append(key)
        return ok

    def healthcheck(self) -> tuple[bool, str]:
        return self._inner.healthcheck()

    def exists(self, key: str) -> bool:
        return self._inner._resolve_key(key).is_file()

    def disk_file_count(self) -> int:
        return sum(1 for p in self._inner.root_dir.rglob("*") if p.is_file())


class _FakeS3Client:
    def __init__(self, behavior: dict[str, Exception | None] | None = None) -> None:
        self.behavior = behavior or {}
        self.calls: list[tuple[str, str]] = []

    def delete_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        self.calls.append((Bucket, Key))
        outcome = self.behavior.get(Key)
        if outcome is not None:
            raise outcome
        return {"ResponseMetadata": {"HTTPStatusCode": 204}}


def _setup_org_and_project(client: TestClient, name: str = "Cleanup Test") -> tuple[str, str]:
    suffix = uuid.uuid4().hex[:8]
    register_and_login(client, f"cleanup-{suffix}@vlsi.example.com", "Cleanup Engineer")
    org_id = client.get("/api/v1/organizations").json()["items"][0]["id"]
    proj = client.post(
        "/api/v1/projects",
        json={"organization_id": org_id, "name": f"{name} {suffix}"},
        headers=CSRF_HEADERS,
    )
    assert proj.status_code == 201, proj.text
    return org_id, proj.json()["id"]


def _create_revision_and_upload(
    client: TestClient, project_id: str, label: str, files: list[tuple[str, bytes]]
) -> tuple[str, list[str]]:
    rev = client.post(
        f"/api/v1/projects/{project_id}/revisions",
        json={"label": label},
        headers=CSRF_HEADERS,
    )
    assert rev.status_code == 201, rev.text
    rev_id = rev.json()["id"]
    file_ids: list[str] = []
    for rel_path, payload in files:
        filename = rel_path.rsplit("/", 1)[-1]
        up = client.post(
            f"/api/v1/revisions/{rev_id}/files",
            files={"file": (filename, payload, "text/plain")},
            data={"relative_path": rel_path},
            headers=CSRF_HEADERS,
        )
        assert up.status_code == 201, up.text
        file_ids.append(up.json()["id"])
    return rev_id, file_ids


def _fetch_audit_rows(action: str, resource_id: str) -> list[AuditLog]:
    db = get_session_factory()()
    try:
        return list(
            db.execute(
                select(AuditLog)
                .where(AuditLog.action == action, AuditLog.resource_id == resource_id)
                .order_by(AuditLog.created_at.asc(), AuditLog.id.asc())
            )
            .scalars()
            .all()
        )
    finally:
        db.close()


@pytest.mark.integration
def test_delete_empty_project_skips_pending_cleanup(
    isolated_env: dict[str, object], tmp_path: Path
) -> None:
    storage = FaultyLocalStorageBackend(tmp_path / "storage_empty")
    set_storage_override(storage)
    app = isolated_env["app"]

    with TestClient(app) as client:  # type: ignore[arg-type]
        _, project_id = _setup_org_and_project(client, "Empty Project")
        res = client.delete(f"/api/v1/projects/{project_id}", headers=CSRF_HEADERS)
        assert res.status_code == 204

        assert _fetch_audit_rows(CLEANUP_PENDING_ACTION, project_id) == []
        assert _fetch_audit_rows(CLEANUP_COMPLETED_ACTION, project_id) == []
        assert _fetch_audit_rows(CLEANUP_FAILED_ACTION, project_id) == []
        delete_logs = _fetch_audit_rows("project.delete", project_id)
        assert len(delete_logs) == 1
        assert delete_logs[0].details_json["storage_object_count"] == 0
        assert storage.disk_file_count() == 0


@pytest.mark.integration
def test_delete_project_cascades_revisions_and_deletes_all_local_files(
    isolated_env: dict[str, object], tmp_path: Path
) -> None:
    storage = FaultyLocalStorageBackend(tmp_path / "storage_multi")
    set_storage_override(storage)
    app = isolated_env["app"]

    with TestClient(app) as client:  # type: ignore[arg-type]
        _, project_id = _setup_org_and_project(client, "Multi Rev")
        _create_revision_and_upload(
            client,
            project_id,
            "rev-1",
            [("rtl/a.sv", b"module a; endmodule\n"), ("rtl/b.sv", b"module b; endmodule\n")],
        )
        _create_revision_and_upload(
            client,
            project_id,
            "rev-2",
            [("rtl/c.sv", b"module c; endmodule\n"), ("rtl/d.sv", b"module d; endmodule\n")],
        )

        db = get_session_factory()()
        try:
            keys = list(
                db.execute(
                    select(SourceFile.storage_key).where(
                        SourceFile.project_id == uuid.UUID(project_id)
                    )
                )
                .scalars()
                .all()
            )
        finally:
            db.close()

        assert len(keys) == 4
        assert all(storage.exists(k) for k in keys)

        res = client.delete(f"/api/v1/projects/{project_id}", headers=CSRF_HEADERS)
        assert res.status_code == 204

        db = get_session_factory()()
        try:
            pid = uuid.UUID(project_id)
            assert db.get(Project, pid) is None
            assert (
                db.execute(select(DesignRevision).where(DesignRevision.project_id == pid)).all()
                == []
            )
            assert db.execute(select(SourceFile).where(SourceFile.project_id == pid)).all() == []
        finally:
            db.close()

        assert storage.disk_file_count() == 0
        assert all(not storage.exists(k) for k in keys)

        pending = _fetch_audit_rows(CLEANUP_PENDING_ACTION, project_id)
        completed = _fetch_audit_rows(CLEANUP_COMPLETED_ACTION, project_id)
        assert len(pending) == 1
        assert set(pending[0].details_json["pending_keys"]) == set(keys)
        assert len(completed) == 1
        assert completed[0].status == AuditStatus.SUCCESS
        assert completed[0].details_json["cleanup_id"] == pending[0].details_json["cleanup_id"]
        assert completed[0].details_json["deleted_count"] == 4


@pytest.mark.integration
def test_s3_delete_object_checked_semantics(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    fake_client = _FakeS3Client(
        {
            "ok-key": None,
            "absent-nosuchkey": ClientError(
                {"Error": {"Code": "NoSuchKey", "Message": "Not found"}}, "DeleteObject"
            ),
            "absent-404": ClientError(
                {"Error": {"Code": "404", "Message": "Not found"}}, "DeleteObject"
            ),
            "denied-key": ClientError(
                {"Error": {"Code": "AccessDenied", "Message": "Forbidden"}}, "DeleteObject"
            ),
            "server-500-key": ClientError(
                {"Error": {"Code": "500", "Message": "Internal error"}}, "DeleteObject"
            ),
            "botocore-key": BotoCoreError(),
        }
    )

    monkeypatch.setattr("app.services.storage.boto3.client", lambda *a, **kw: fake_client)
    backend = S3StorageBackend(get_settings())

    with caplog.at_level(logging.WARNING, logger="app.services.storage"):
        assert backend.delete_object_checked("ok-key") is True
        assert backend.delete_object_checked("absent-nosuchkey") is True
        assert backend.delete_object_checked("absent-404") is True
        assert backend.delete_object_checked("denied-key") is False
        assert backend.delete_object_checked("server-500-key") is False
        assert backend.delete_object_checked("botocore-key") is False

    warnings = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert any("denied-key" in msg and "ClientError" in msg for msg in warnings)
    assert any("server-500-key" in msg and "ClientError" in msg for msg in warnings)
    assert any("botocore-key" in msg and "BotoCoreError" in msg for msg in warnings)

    deleted, failed = delete_storage_keys(
        backend, ["ok-key", "ok-key", "absent-404", "denied-key", "denied-key"]
    )
    assert deleted == ["ok-key", "absent-404"]
    assert failed == ["denied-key"]


@pytest.mark.integration
def test_partial_delete_failure_and_idempotent_replay(
    isolated_env: dict[str, object], tmp_path: Path
) -> None:
    storage = FaultyLocalStorageBackend(tmp_path / "storage_partial")
    set_storage_override(storage)
    app = isolated_env["app"]

    with TestClient(app) as client:  # type: ignore[arg-type]
        _, project_id = _setup_org_and_project(client, "Partial Failure")
        _create_revision_and_upload(
            client,
            project_id,
            "rev-1",
            [
                ("rtl/one.sv", b"module one; endmodule\n"),
                ("rtl/two.sv", b"module two; endmodule\n"),
                ("rtl/three.sv", b"module three; endmodule\n"),
            ],
        )

        db = get_session_factory()()
        try:
            keys = list(
                db.execute(
                    select(SourceFile.storage_key)
                    .where(SourceFile.project_id == uuid.UUID(project_id))
                    .order_by(SourceFile.relative_path.asc())
                )
                .scalars()
                .all()
            )
        finally:
            db.close()

        assert len(keys) == 3
        stuck_key = keys[1]
        storage.failing_keys.add(stuck_key)

        res = client.delete(f"/api/v1/projects/{project_id}", headers=CSRF_HEADERS)
        assert res.status_code == 204

        assert not storage.exists(keys[0])
        assert storage.exists(stuck_key)
        assert not storage.exists(keys[2])
        assert storage.disk_file_count() == 1

        failed_rows = _fetch_audit_rows(CLEANUP_FAILED_ACTION, project_id)
        assert len(failed_rows) == 1
        assert failed_rows[0].status == AuditStatus.FAILURE
        assert failed_rows[0].details_json["deleted_count"] == 2
        assert failed_rows[0].details_json["failed_count"] == 1
        assert failed_rows[0].details_json["failed_keys"] == [stuck_key]
        assert _fetch_audit_rows(CLEANUP_COMPLETED_ACTION, project_id) == []

        # Clear fault and replay immediately (bypassing backoff for deterministic test)
        storage.failing_keys.clear()
        db = get_session_factory()()
        try:
            first_replay = replay_pending_storage_cleanups(
                db, storage=storage, respect_backoff=False
            )
            db.commit()
            second_replay = replay_pending_storage_cleanups(
                db, storage=storage, respect_backoff=False
            )
            db.commit()
        finally:
            db.close()

        assert first_replay == {
            "cleanups_attempted": 1,
            "cleanups_completed": 1,
            "objects_deleted": 1,
            "objects_failed": 0,
        }
        assert second_replay == {
            "cleanups_attempted": 0,
            "cleanups_completed": 0,
            "objects_deleted": 0,
            "objects_failed": 0,
        }
        assert storage.disk_file_count() == 0
        completed_rows = _fetch_audit_rows(CLEANUP_COMPLETED_ACTION, project_id)
        assert len(completed_rows) == 1
        assert completed_rows[0].details_json["deleted_count"] == 1


@pytest.mark.integration
def test_replay_uses_latest_failed_attempt_and_ignores_completed_for_limit(
    isolated_env: dict[str, object], tmp_path: Path
) -> None:
    from app.models import Organization, User

    storage = FaultyLocalStorageBackend(tmp_path / "storage_replay_order")
    db = get_session_factory()()
    try:
        owner = User(
            email=f"replay-ord-{uuid.uuid4().hex[:8]}@vlsi.example.com",
            full_name="Replay Order Owner",
            password_hash="not-used",
        )
        db.add(owner)
        db.flush()
        old_org = Organization(
            name="Old Org", slug=f"old-{uuid.uuid4().hex[:8]}", created_by=owner.id
        )
        new_org = Organization(
            name="New Org", slug=f"new-{uuid.uuid4().hex[:8]}", created_by=owner.id
        )
        db.add_all([old_org, new_org])
        db.flush()
        old_org_id = old_org.id
        new_org_id = new_org.id
        old_project_id = uuid.uuid4()
        new_project_id = uuid.uuid4()
        k1 = f"orgs/{new_org_id}/projects/{new_project_id}/revisions/r1/files/k1"
        k2 = f"orgs/{new_org_id}/projects/{new_project_id}/revisions/r1/files/k2"
        k3 = f"orgs/{new_org_id}/projects/{new_project_id}/revisions/r1/files/k3"
        k_old = f"orgs/{old_org_id}/projects/{old_project_id}/revisions/r1/files/gone"
        storage.put_bytes(k1, b"1", "text/plain")
        storage.put_bytes(k2, b"2", "text/plain")
        storage.put_bytes(k3, b"3", "text/plain")
        storage.put_bytes("k-new", b"n", "text/plain")
        base_time = utcnow() - timedelta(hours=1)

        # Older already-completed cleanup (must not consume limit=1)
        cid_done = str(uuid.uuid4())
        done_pending = AuditLog(
            action=CLEANUP_PENDING_ACTION,
            resource_type="project",
            resource_id=str(old_project_id),
            organization_id=old_org_id,
            status=AuditStatus.SUCCESS,
            details_json={"cleanup_id": cid_done, "pending_keys": [k_old]},
            created_at=base_time,
        )
        done_completed = AuditLog(
            action=CLEANUP_COMPLETED_ACTION,
            resource_type="project",
            resource_id=str(old_project_id),
            organization_id=old_org_id,
            status=AuditStatus.SUCCESS,
            details_json={"cleanup_id": cid_done, "deleted_count": 1},
            created_at=base_time + timedelta(seconds=1),
        )

        # Cleanup with two failed attempts; replay must intersect to [k3]
        cid_multi = str(uuid.uuid4())
        multi_pending = AuditLog(
            action=CLEANUP_PENDING_ACTION,
            resource_type="project",
            resource_id=str(new_project_id),
            organization_id=new_org_id,
            status=AuditStatus.SUCCESS,
            details_json={"cleanup_id": cid_multi, "pending_keys": [k1, k2, k3]},
            created_at=base_time + timedelta(seconds=5),
        )
        fail_1 = AuditLog(
            action=CLEANUP_FAILED_ACTION,
            resource_type="project",
            resource_id=str(new_project_id),
            organization_id=new_org_id,
            status=AuditStatus.FAILURE,
            details_json={
                "cleanup_id": cid_multi,
                "deleted_count": 1,
                "failed_count": 2,
                "failed_keys": [k2, k3],
            },
            created_at=base_time + timedelta(seconds=10),
        )
        fail_2 = AuditLog(
            action=CLEANUP_FAILED_ACTION,
            resource_type="project",
            resource_id=str(new_project_id),
            organization_id=new_org_id,
            status=AuditStatus.FAILURE,
            details_json={
                "cleanup_id": cid_multi,
                "deleted_count": 1,
                "failed_count": 1,
                "failed_keys": [k3],
            },
            created_at=base_time + timedelta(seconds=20),
        )
        db.add_all([done_pending, done_completed, multi_pending, fail_1, fail_2])
        db.commit()

        summary = replay_pending_storage_cleanups(db, storage=storage, limit=1)
        db.commit()
        assert summary == {
            "cleanups_attempted": 1,
            "cleanups_completed": 1,
            "objects_deleted": 1,
            "objects_failed": 0,
        }
        assert not storage.exists(k3)
        # k1 and k2 were not in latest intersected failed_keys, proving fail_2 narrowed cleanly
        assert storage.exists(k1)
        assert storage.exists(k2)
    finally:
        db.close()


@pytest.mark.integration
def test_db_rollback_during_delete_project_deletes_zero_blobs(
    isolated_env: dict[str, object], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = FaultyLocalStorageBackend(tmp_path / "storage_rollback")
    set_storage_override(storage)
    app = isolated_env["app"]

    original_commit = Session.commit

    def fail_project_delete_commit(self: Session) -> None:
        if any(isinstance(obj, Project) for obj in self.deleted):
            raise RuntimeError("simulated DB commit failure during project delete")
        original_commit(self)

    with TestClient(app, raise_server_exceptions=False) as client:  # type: ignore[arg-type]
        _, project_id = _setup_org_and_project(client, "Rollback Project")
        _create_revision_and_upload(
            client,
            project_id,
            "rev-1",
            [("rtl/keep.sv", b"module keep; endmodule\n")],
        )

        db = get_session_factory()()
        try:
            key = db.execute(
                select(SourceFile.storage_key).where(SourceFile.project_id == uuid.UUID(project_id))
            ).scalar_one()
        finally:
            db.close()

        monkeypatch.setattr(Session, "commit", fail_project_delete_commit)
        res = client.delete(f"/api/v1/projects/{project_id}", headers=CSRF_HEADERS)
        assert res.status_code == 500
        monkeypatch.setattr(Session, "commit", original_commit)

        assert storage.deleted_keys == []
        assert storage.exists(key)
        assert storage.disk_file_count() == 1

        db = get_session_factory()()
        try:
            assert db.get(Project, uuid.UUID(project_id)) is not None
        finally:
            db.close()
        assert _fetch_audit_rows(CLEANUP_PENDING_ACTION, project_id) == []


@pytest.mark.integration
def test_repeated_delete_project_returns_404(
    isolated_env: dict[str, object], tmp_path: Path
) -> None:
    storage = FaultyLocalStorageBackend(tmp_path / "storage_repeat")
    set_storage_override(storage)
    app = isolated_env["app"]

    with TestClient(app) as client:  # type: ignore[arg-type]
        _, project_id = _setup_org_and_project(client, "Repeat Delete")
        first = client.delete(f"/api/v1/projects/{project_id}", headers=CSRF_HEADERS)
        assert first.status_code == 204
        second = client.delete(f"/api/v1/projects/{project_id}", headers=CSRF_HEADERS)
        assert second.status_code == 404
        assert second.json()["error"]["code"] == "PROJECT_NOT_FOUND"


@pytest.mark.integration
def test_delete_project_with_sealed_revision_returns_409_and_keeps_blobs(
    isolated_env: dict[str, object], tmp_path: Path
) -> None:
    storage = FaultyLocalStorageBackend(tmp_path / "storage_sealed")
    set_storage_override(storage)
    app = isolated_env["app"]

    with TestClient(app) as client:  # type: ignore[arg-type]
        _, project_id = _setup_org_and_project(client, "Sealed Project")
        rev_id, _ = _create_revision_and_upload(
            client,
            project_id,
            "rev-sealed",
            [("rtl/immutable.sv", b"module imm; endmodule\n")],
        )
        seal = client.post(f"/api/v1/revisions/{rev_id}/seal", headers=CSRF_HEADERS)
        assert seal.status_code == 200

        res = client.delete(f"/api/v1/projects/{project_id}", headers=CSRF_HEADERS)
        assert res.status_code == 409
        assert res.json()["error"]["code"] == "PROJECT_HAS_IMMUTABLE_HISTORY"
        assert storage.deleted_keys == []
        assert storage.disk_file_count() == 1
        assert _fetch_audit_rows(CLEANUP_PENDING_ACTION, project_id) == []


@pytest.mark.integration
def test_delete_project_cleans_up_defensive_artifact_keys(
    isolated_env: dict[str, object], tmp_path: Path
) -> None:
    storage = FaultyLocalStorageBackend(tmp_path / "storage_artifacts")
    set_storage_override(storage)
    app = isolated_env["app"]

    with TestClient(app) as client:  # type: ignore[arg-type]
        org_id, project_a_id = _setup_org_and_project(client, "Artifact Target")
        # Create a sibling project owning a real EdaJob row so Artifact FK is valid while
        # project_a legitimately has job_count == 0 (defensive cleanup coverage).
        project_b = client.post(
            "/api/v1/projects",
            json={"organization_id": org_id, "name": "Job Holder"},
            headers=CSRF_HEADERS,
        )
        assert project_b.status_code == 201
        project_b_id = project_b.json()["id"]
        rev_b = client.post(
            f"/api/v1/projects/{project_b_id}/revisions",
            json={"label": "rev-job", "auto_seal": True},
            headers=CSRF_HEADERS,
        )
        assert rev_b.status_code == 201

        db = get_session_factory()()
        try:
            user = db.execute(select(User).limit(1)).scalar_one()
            job = EdaJob(
                organization_id=uuid.UUID(org_id),
                project_id=uuid.UUID(project_b_id),
                revision_id=uuid.UUID(rev_b.json()["id"]),
                submitted_by=user.id,
                job_type=JobType.REFERENCE,
            )
            db.add(job)
            db.flush()

            artifact_id = uuid.uuid4()
            art_key = build_artifact_storage_key(
                uuid.UUID(org_id), uuid.UUID(project_a_id), job.id, artifact_id
            )
            stored = storage.put_bytes(art_key, b'{"report":"ok"}', "application/json")
            art = Artifact(
                id=artifact_id,
                job_id=job.id,
                project_id=uuid.UUID(project_a_id),
                organization_id=uuid.UUID(org_id),
                name="report.json",
                size_bytes=stored.size_bytes,
                sha256_hash=stored.sha256_hash,
                storage_bucket=stored.bucket,
                storage_key=art_key,
            )
            db.add(art)
            db.commit()
        finally:
            db.close()

        assert storage.exists(art_key)
        res = client.delete(f"/api/v1/projects/{project_a_id}", headers=CSRF_HEADERS)
        assert res.status_code == 204
        assert not storage.exists(art_key)
        completed = _fetch_audit_rows(CLEANUP_COMPLETED_ACTION, project_a_id)
        assert len(completed) == 1
        assert completed[0].details_json["deleted_count"] == 1


@pytest.mark.integration
def test_local_delete_object_checked_handles_oserror(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    backend = LocalStorageBackend(tmp_path / "local_oserr")
    backend.put_bytes("dir/file.sv", b"module m; endmodule\n", "text/plain")

    def boom(self: Path, *, missing_ok: bool = False) -> None:
        raise PermissionError("file locked")

    monkeypatch.setattr(Path, "unlink", boom)
    with caplog.at_level(logging.WARNING, logger="app.services.storage"):
        assert backend.delete_object_checked("dir/file.sv") is False

    warnings = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert any("dir/file.sv" in msg and "PermissionError" in msg for msg in warnings)


@pytest.mark.integration
def test_record_cleanup_result_and_post_commit_audit_failure_resilience(
    isolated_env: dict[str, object], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = FaultyLocalStorageBackend(tmp_path / "storage_post_commit")
    set_storage_override(storage)
    app = isolated_env["app"]

    from app.routes import projects as projects_route

    def fail_post_commit_audit(
        db: Session,
        *,
        project_id: uuid.UUID,
        organization_id: uuid.UUID | None,
        cleanup_id: str,
        deleted_keys: list[str],
        failed_keys: list[str],
        actor_user_id: uuid.UUID | None = None,
    ) -> None:
        raise RuntimeError("audit write failed after project commit")

    with TestClient(app) as client:  # type: ignore[arg-type]
        org_id, project_id = _setup_org_and_project(client, "Audit Resilience")
        _create_revision_and_upload(
            client, project_id, "rev-1", [("rtl/a.sv", b"module a; endmodule\n")]
        )

        monkeypatch.setattr(projects_route, "record_cleanup_result", fail_post_commit_audit)
        res = client.delete(f"/api/v1/projects/{project_id}", headers=CSRF_HEADERS)
        assert res.status_code == 204
        assert storage.disk_file_count() == 0
        # Pending row remains durable for idempotent replay
        assert len(_fetch_audit_rows(CLEANUP_PENDING_ACTION, project_id)) == 1
        assert _fetch_audit_rows(CLEANUP_COMPLETED_ACTION, project_id) == []

        # Unit check on record_cleanup_result + record_audit_log directly
        db = get_session_factory()()
        try:
            cid = str(uuid.uuid4())
            record_audit_log(
                db,
                action=CLEANUP_PENDING_ACTION,
                resource_type="project",
                resource_id=project_id,
                organization_id=uuid.UUID(org_id),
                details={"cleanup_id": cid, "pending_keys": ["absent-key"]},
            )
            record_cleanup_result(
                db,
                project_id=uuid.UUID(project_id),
                organization_id=uuid.UUID(org_id),
                cleanup_id=cid,
                deleted_keys=["absent-key"],
                failed_keys=[],
            )
            db.commit()
        finally:
            db.close()
        assert len(_fetch_audit_rows(CLEANUP_COMPLETED_ACTION, project_id)) == 1
