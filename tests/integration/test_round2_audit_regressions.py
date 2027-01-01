"""Regression tests for Round 2 independent audit findings (H1-H3, M1-M5, L2)."""

from __future__ import annotations

import uuid
from datetime import timedelta
from pathlib import Path

import pytest
from apps.api.tests.conftest import CSRF_HEADERS, register_and_login
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database import get_session_factory, utcnow
from app.models import AuditLog, EdaJob, JobStatus
from app.services import celery_app as celery_module
from app.services.job_service import store_job_artifact
from app.services.storage import LocalStorageBackend, set_storage_override
from app.services.storage_cleanup import (
    CLEANUP_COMPLETED_ACTION,
    CLEANUP_FAILED_ACTION,
    CLEANUP_PENDING_ACTION,
    replay_pending_storage_cleanups,
)


@pytest.mark.integration
def test_auth_refresh_emits_clear_cookies_and_revokes_replay_chain(client: TestClient) -> None:
    register_and_login(client, "replay@vlsi.example.com", "Replay Tester")
    old_refresh = client.cookies.get("vlsi_refresh_token")
    assert old_refresh

    # Legitimate rotation issues a new refresh token
    rot = client.post("/api/v1/auth/refresh", headers=CSRF_HEADERS)
    assert rot.status_code == 200
    new_refresh = client.cookies.get("vlsi_refresh_token")
    assert new_refresh and new_refresh != old_refresh

    # Replaying old_refresh must emit Max-Age=0 deletion cookies AND revoke descendant
    client.cookies.set("vlsi_refresh_token", old_refresh, path="/api/v1/auth")
    replay = client.post("/api/v1/auth/refresh", headers=CSRF_HEADERS)
    assert replay.status_code == 401
    set_cookies = replay.headers.get_list("set-cookie")
    assert any("vlsi_access_token=" in c and "Max-Age=0" in c for c in set_cookies)
    assert any("vlsi_refresh_token=" in c and "Max-Age=0" in c for c in set_cookies)

    # Descendant token must now also be rejected (revoked by replay response)
    client.cookies.set("vlsi_refresh_token", new_refresh, path="/api/v1/auth")
    desc = client.post("/api/v1/auth/refresh", headers=CSRF_HEADERS)
    assert desc.status_code == 401

    db = get_session_factory()()
    try:
        ev = db.execute(
            select(AuditLog).where(AuditLog.action == "auth.refresh_replay_detected")
        ).scalar_one_or_none()
        assert ev is not None
        assert ev.details_json["revoked_descendants"] >= 1
    finally:
        db.close()


@pytest.mark.integration
def test_replay_ignores_malformed_failed_keys_respects_max_attempts_and_prefix(
    isolated_env: dict[str, object], tmp_path: Path
) -> None:
    from app.models import Organization, User

    storage = LocalStorageBackend(tmp_path / "storage_audit_h3")
    proj_id = uuid.uuid4()
    other_proj_id = uuid.uuid4()

    db = get_session_factory()()
    try:
        owner = User(
            email=f"h3-{uuid.uuid4().hex[:8]}@vlsi.example.com",
            full_name="H3 Owner",
            password_hash="not-used",
        )
        db.add(owner)
        db.flush()
        org = Organization(name="H3 Org", slug=f"h3-{uuid.uuid4().hex[:8]}", created_by=owner.id)
        db.add(org)
        db.flush()
        org_id = org.id
        valid_key = f"orgs/{org_id}/projects/{proj_id}/revisions/r1/files/ok.v"
        foreign_key = f"orgs/{org_id}/projects/{other_proj_id}/revisions/r1/files/foreign.v"
        storage.put_bytes(valid_key, b"module ok; endmodule\n", "text/plain")
        storage.put_bytes(foreign_key, b"module f; endmodule\n", "text/plain")
        base_time = utcnow() - timedelta(hours=2)
        cid_malformed = str(uuid.uuid4())
        db.add_all(
            [
                AuditLog(
                    action=CLEANUP_PENDING_ACTION,
                    resource_type="project",
                    resource_id=str(proj_id),
                    organization_id=org_id,
                    details_json={
                        "cleanup_id": cid_malformed,
                        "pending_keys": [valid_key, foreign_key],
                    },
                    created_at=base_time,
                ),
                # Malformed empty failed_keys must NOT close valid_key as completed
                AuditLog(
                    action=CLEANUP_FAILED_ACTION,
                    resource_type="project",
                    resource_id=str(proj_id),
                    organization_id=org_id,
                    details_json={"cleanup_id": cid_malformed, "failed_keys": []},
                    created_at=base_time + timedelta(seconds=10),
                ),
            ]
        )
        # Permanently exhausted cleanup must be skipped so cid_malformed runs even with limit=1
        cid_exhausted = str(uuid.uuid4())
        db.add(
            AuditLog(
                action=CLEANUP_PENDING_ACTION,
                resource_type="project",
                resource_id=str(proj_id),
                organization_id=org_id,
                details_json={"cleanup_id": cid_exhausted, "pending_keys": [valid_key]},
                created_at=base_time - timedelta(minutes=10),
            )
        )
        for i in range(10):
            db.add(
                AuditLog(
                    action=CLEANUP_FAILED_ACTION,
                    resource_type="project",
                    resource_id=str(proj_id),
                    organization_id=org_id,
                    details_json={"cleanup_id": cid_exhausted, "failed_keys": [valid_key]},
                    created_at=base_time - timedelta(minutes=9) + timedelta(seconds=i),
                )
            )
        db.commit()

        summary = replay_pending_storage_cleanups(
            db, storage=storage, limit=1, max_attempts=10, respect_backoff=False
        )
        db.commit()
        assert summary["cleanups_attempted"] == 1
        assert summary["cleanups_completed"] == 1
        assert summary["objects_deleted"] == 1
        # Valid key deleted; out-of-prefix foreign key strictly untouched!
        assert not storage._resolve_key(valid_key).exists()
        assert storage._resolve_key(foreign_key).exists()
        completed = (
            db.execute(select(AuditLog).where(AuditLog.action == CLEANUP_COMPLETED_ACTION))
            .scalars()
            .all()
        )
        assert [c.details_json["cleanup_id"] for c in completed] == [cid_malformed]
    finally:
        db.close()


@pytest.mark.integration
def test_recover_stale_task_commits_job_recovery_before_cleanup_replay(
    isolated_env: dict[str, object], client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    register_and_login(client, "h2@vlsi.example.com", "H2 Tester")
    org_id = client.get("/api/v1/organizations").json()["items"][0]["id"]
    proj = client.post(
        "/api/v1/projects",
        json={"organization_id": org_id, "name": "H2 Proj"},
        headers=CSRF_HEADERS,
    ).json()
    rev = client.post(
        f"/api/v1/projects/{proj['id']}/revisions",
        json={"label": "r1", "auto_seal": True},
        headers=CSRF_HEADERS,
    ).json()
    job_data = client.post(
        "/api/v1/jobs",
        json={"project_id": proj["id"], "revision_id": rev["id"], "job_type": "REFERENCE"},
        headers=CSRF_HEADERS,
    ).json()
    job_id = uuid.UUID(job_data["id"])

    db = get_session_factory()()
    try:
        j = db.get(EdaJob, job_id)
        assert j is not None
        j.status = JobStatus.RUNNING
        j.claimed_at = utcnow() - timedelta(seconds=30)
        j.started_at = utcnow() - timedelta(seconds=30)
        j.lease_expires_at = utcnow() - timedelta(seconds=10)
        db.commit()
    finally:
        db.close()

    def _boom_cleanup(_db: Session) -> dict[str, int]:
        # Verify Transaction 1 already committed before storage cleanup executes!
        probe = get_session_factory()()
        try:
            persisted = probe.get(EdaJob, job_id)
            assert persisted is not None and persisted.status == JobStatus.QUEUED
            assert persisted.retry_count == 1
        finally:
            probe.close()
        raise RuntimeError("S3 outage")

    monkeypatch.setattr(celery_module, "replay_pending_storage_cleanups", _boom_cleanup)
    monkeypatch.setattr(celery_module, "enqueue_reference_job", lambda _jid: None)

    summary = celery_module.recover_stale_task()
    assert summary["jobs_requeued"] == 1

    verify = get_session_factory()()
    try:
        j_after = verify.get(EdaJob, job_id)
        assert j_after is not None
        assert j_after.status == JobStatus.QUEUED
        assert j_after.retry_count == 1
        assert j_after.started_at is None
        assert j_after.claimed_at is None
    finally:
        verify.close()


@pytest.mark.integration
def test_worker_status_allowlist_and_manual_recover_re_enqueue(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    register_and_login(client, "m1m2@vlsi.example.com", "M1M2 Tester")
    org_id = client.get("/api/v1/organizations").json()["items"][0]["id"]
    proj = client.post(
        "/api/v1/projects",
        json={"organization_id": org_id, "name": "M1M2 Proj"},
        headers=CSRF_HEADERS,
    ).json()
    rev = client.post(
        f"/api/v1/projects/{proj['id']}/revisions",
        json={"label": "r1", "auto_seal": True},
        headers=CSRF_HEADERS,
    ).json()
    prov = client.post(
        "/api/v1/workers/provision",
        json={"organization_id": org_id, "name": "sh-1", "hostname": "h1"},
        headers=CSRF_HEADERS,
    ).json()
    token = prov["worker_token"]
    worker_headers = {"X-Worker-Token": token}
    reg = client.post(
        "/api/v1/workers/register",
        json={"name": "sh-1", "hostname": "h1"},
        headers=worker_headers,
    )
    assert reg.status_code == 200
    job_data = client.post(
        "/api/v1/jobs",
        json={"project_id": proj["id"], "revision_id": rev["id"], "job_type": "REFERENCE"},
        headers=CSRF_HEADERS,
    ).json()
    job_id = job_data["id"]

    claim = client.post("/api/v1/workers/jobs/claim", headers=worker_headers)
    assert claim.status_code == 200
    assert claim.json()["job"]["id"] == job_id
    fenced_headers = {**worker_headers, "X-Job-Fencing-Token": claim.json()["fencing_token"]}

    for bad_status in ("QUEUED", "CANCELLED", "TIMEOUT"):
        res = client.post(
            f"/api/v1/workers/jobs/{job_id}/status",
            json={"status": bad_status},
            headers=fenced_headers,
        )
        assert res.status_code == 403, (bad_status, res.text)

    # Expire lease and call POST /workers/recover -> must re-enqueue unpinned job to Celery
    db = get_session_factory()()
    try:
        j = db.get(EdaJob, uuid.UUID(job_id))
        assert j is not None
        j.lease_expires_at = utcnow() - timedelta(seconds=10)
        db.commit()
    finally:
        db.close()

    enqueued: list[uuid.UUID] = []
    monkeypatch.setattr(
        "app.routes.workers.enqueue_reference_job", lambda jid: enqueued.append(jid)
    )
    rec = client.post("/api/v1/workers/recover", headers=CSRF_HEADERS)
    assert rec.status_code == 200
    assert rec.json()["jobs_requeued"] == 1
    assert enqueued == [uuid.UUID(job_id)]


@pytest.mark.integration
def test_store_job_artifact_deletes_blob_on_flush_failure(
    isolated_env: dict[str, object],
    client: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage = LocalStorageBackend(tmp_path / "art_flush_fail")
    set_storage_override(storage)
    register_and_login(client, "m4@vlsi.example.com", "M4 Tester")
    org_id = client.get("/api/v1/organizations").json()["items"][0]["id"]
    proj = client.post(
        "/api/v1/projects",
        json={"organization_id": org_id, "name": "M4 Proj"},
        headers=CSRF_HEADERS,
    ).json()
    rev = client.post(
        f"/api/v1/projects/{proj['id']}/revisions",
        json={"label": "r1", "auto_seal": True},
        headers=CSRF_HEADERS,
    ).json()
    job_data = client.post(
        "/api/v1/jobs",
        json={"project_id": proj["id"], "revision_id": rev["id"], "job_type": "REFERENCE"},
        headers=CSRF_HEADERS,
    ).json()

    db = get_session_factory()()
    try:
        job = db.get(EdaJob, uuid.UUID(job_data["id"]))
        assert job is not None

        def _boom_flush() -> None:
            raise RuntimeError("DB flush failed")

        monkeypatch.setattr(db, "flush", _boom_flush)
        with pytest.raises(RuntimeError, match="DB flush failed"):
            store_job_artifact(
                db,
                job=job,
                name="bad\r\nreport.json",
                data=b'{"ok": true}',
                content_type="application/json",
            )
    finally:
        db.rollback()
        db.close()

    # Zero orphaned blobs left on disk
    assert sum(1 for p in storage.root_dir.rglob("*") if p.is_file()) == 0
