"""Security regression tests for tenant-scoped recovery and worker upload ownership fencing."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

import pytest
from apps.api.tests.conftest import CSRF_HEADERS, register_and_login
from fastapi.testclient import TestClient
from sqlalchemy import select
from starlette.datastructures import UploadFile

from app.database import get_session_factory, utcnow
from app.models import (
    Artifact,
    AuditLog,
    EdaJob,
    JobStatus,
    OrganizationMember,
    Role,
    User,
    Worker,
    WorkerStatus,
    WorkerType,
)
from app.security.passwords import hash_token
from app.services.job_service import compute_job_fencing_token, recover_stale_jobs_and_workers
from app.services.storage import LocalStorageBackend


@dataclass(slots=True)
class OrgFixtures:
    org_id: uuid.UUID
    worker_id: uuid.UUID
    worker_token: str
    job_id: uuid.UUID
    fencing_token: str


def _login(client: TestClient, email: str, password: str = "StrongPass#2026") -> None:
    res = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
        headers=CSRF_HEADERS,
    )
    assert res.status_code == 200, res.text


def _logout(client: TestClient) -> None:
    res = client.post("/api/v1/auth/logout", headers=CSRF_HEADERS)
    assert res.status_code == 204, res.text


def _create_org_with_stale_worker_and_job(
    client: TestClient,
    *,
    label: str,
    owner_email: str,
    register_owner: bool = True,
) -> OrgFixtures:
    if register_owner:
        register_and_login(client, owner_email, f"Owner {label}")
        org_id_str = client.get("/api/v1/organizations").json()["items"][0]["id"]
    else:
        org_res = client.post(
            "/api/v1/organizations",
            json={"name": f"Org {label}", "slug": f"org-{label}-{uuid.uuid4().hex[:6]}"},
            headers=CSRF_HEADERS,
        )
        assert org_res.status_code == 201, org_res.text
        org_id_str = org_res.json()["id"]

    proj = client.post(
        "/api/v1/projects",
        json={"organization_id": org_id_str, "name": f"Proj {label}"},
        headers=CSRF_HEADERS,
    )
    assert proj.status_code == 201, proj.text
    rev = client.post(
        f"/api/v1/projects/{proj.json()['id']}/revisions",
        json={"label": f"rev-{label}", "auto_seal": True},
        headers=CSRF_HEADERS,
    )
    assert rev.status_code == 201, rev.text
    job = client.post(
        "/api/v1/jobs",
        json={
            "project_id": proj.json()["id"],
            "revision_id": rev.json()["id"],
            "job_type": "REFERENCE",
            "target_worker_type": "SELF_HOSTED",
        },
        headers=CSRF_HEADERS,
    )
    assert job.status_code == 201, job.text
    prov = client.post(
        "/api/v1/workers/provision",
        json={
            "organization_id": org_id_str,
            "name": f"worker-{label}",
            "hostname": f"{label}.local",
        },
        headers=CSRF_HEADERS,
    )
    assert prov.status_code == 201, prov.text

    org_id = uuid.UUID(org_id_str)
    worker_id = uuid.UUID(prov.json()["worker"]["id"])
    worker_token = prov.json()["worker_token"]
    job_id = uuid.UUID(job.json()["id"])

    db = get_session_factory()()
    try:
        worker = db.get(Worker, worker_id)
        orm_job = db.get(EdaJob, job_id)
        assert worker is not None and orm_job is not None
        now = utcnow()
        worker.status = WorkerStatus.ONLINE
        worker.last_heartbeat_at = now - timedelta(seconds=600)
        orm_job.status = JobStatus.RUNNING
        orm_job.worker_id = worker_id
        orm_job.claimed_at = now - timedelta(seconds=120)
        orm_job.started_at = now - timedelta(seconds=100)
        orm_job.lease_expires_at = now - timedelta(seconds=30)
        db.commit()
        db.refresh(orm_job)
        fencing_token = compute_job_fencing_token(orm_job)
    finally:
        db.close()

    return OrgFixtures(
        org_id=org_id,
        worker_id=worker_id,
        worker_token=worker_token,
        job_id=job_id,
        fencing_token=fencing_token,
    )


def _create_stale_global_worker() -> uuid.UUID:
    db = get_session_factory()()
    try:
        worker = Worker(
            organization_id=None,
            name=f"global-cloud-{uuid.uuid4().hex[:6]}",
            hostname="cloud.internal",
            worker_type=WorkerType.CLOUD,
            status=WorkerStatus.ONLINE,
            api_key_hash=hash_token(f"wk_global_{uuid.uuid4().hex}"),
            last_heartbeat_at=utcnow() - timedelta(seconds=600),
        )
        db.add(worker)
        db.commit()
        return worker.id
    finally:
        db.close()


def _snapshot_worker(worker_id: uuid.UUID) -> WorkerStatus:
    db = get_session_factory()()
    try:
        worker = db.get(Worker, worker_id)
        assert worker is not None
        return worker.status
    finally:
        db.close()


def _snapshot_job(job_id: uuid.UUID) -> tuple[JobStatus, uuid.UUID | None, int]:
    db = get_session_factory()()
    try:
        job = db.get(EdaJob, job_id)
        assert job is not None
        return job.status, job.worker_id, job.retry_count
    finally:
        db.close()


def _list_storage_files(storage: LocalStorageBackend) -> set[Path]:
    return {p for p in storage.root_dir.rglob("*") if p.is_file()}


@pytest.mark.security
def test_unscoped_recover_isolated_to_caller_org_and_excludes_global_worker(
    client: TestClient,
) -> None:
    org_a = _create_org_with_stale_worker_and_job(
        client, label="a", owner_email="admin-a@vlsi.example.com"
    )
    _logout(client)
    org_b = _create_org_with_stale_worker_and_job(
        client, label="b", owner_email="admin-b@vlsi.example.com"
    )
    _logout(client)
    global_worker_id = _create_stale_global_worker()

    _login(client, "admin-a@vlsi.example.com")
    res = client.post("/api/v1/workers/recover", headers=CSRF_HEADERS)
    assert res.status_code == 200, res.text
    assert res.json() == {
        "workers_marked_offline": 1,
        "jobs_requeued": 1,
        "jobs_timed_out": 0,
        "jobs_failed": 0,
    }

    assert _snapshot_worker(org_a.worker_id) == WorkerStatus.OFFLINE
    assert _snapshot_job(org_a.job_id) == (JobStatus.QUEUED, None, 1)

    assert _snapshot_worker(org_b.worker_id) == WorkerStatus.ONLINE
    assert _snapshot_job(org_b.job_id) == (JobStatus.RUNNING, org_b.worker_id, 0)
    assert _snapshot_worker(global_worker_id) == WorkerStatus.ONLINE

    db = get_session_factory()()
    try:
        logs = (
            db.execute(select(AuditLog).where(AuditLog.action == "worker.recover")).scalars().all()
        )
        assert len(logs) == 1
        assert logs[0].organization_id == org_a.org_id
        assert logs[0].resource_type == "worker_recovery"
        assert logs[0].details_json == {
            "organization_ids": [str(org_a.org_id)],
            "workers_marked_offline": 1,
            "jobs_requeued": 1,
            "jobs_timed_out": 0,
            "jobs_failed": 0,
        }
    finally:
        db.close()


@pytest.mark.security
def test_recover_rejects_cross_tenant_and_random_org_id(client: TestClient) -> None:
    _create_org_with_stale_worker_and_job(client, label="a", owner_email="admin-a@vlsi.example.com")
    _logout(client)
    org_b = _create_org_with_stale_worker_and_job(
        client, label="b", owner_email="admin-b@vlsi.example.com"
    )
    _logout(client)

    _login(client, "admin-a@vlsi.example.com")
    cross = client.post(
        f"/api/v1/workers/recover?organization_id={org_b.org_id}",
        headers=CSRF_HEADERS,
    )
    assert cross.status_code == 403, cross.text
    assert cross.json()["error"]["code"] == "FORBIDDEN"

    unknown = client.post(
        f"/api/v1/workers/recover?organization_id={uuid.uuid4()}",
        headers=CSRF_HEADERS,
    )
    assert unknown.status_code == 403, unknown.text
    assert unknown.json()["error"]["code"] == "FORBIDDEN"

    assert _snapshot_worker(org_b.worker_id) == WorkerStatus.ONLINE
    assert _snapshot_job(org_b.job_id) == (JobStatus.RUNNING, org_b.worker_id, 0)

    db = get_session_factory()()
    try:
        logs = (
            db.execute(select(AuditLog).where(AuditLog.action == "worker.recover")).scalars().all()
        )
        assert logs == []
    finally:
        db.close()


@pytest.mark.security
@pytest.mark.parametrize("role", [Role.VIEWER, Role.ENGINEER])
def test_recover_rejects_viewer_and_engineer_roles(client: TestClient, role: Role) -> None:
    org_a = _create_org_with_stale_worker_and_job(
        client, label="a", owner_email="owner-a@vlsi.example.com"
    )
    member_email = f"{role.value.lower()}@vlsi.example.com"
    _logout(client)

    register_and_login(client, member_email, f"Member {role.value}")
    _logout(client)

    _login(client, "owner-a@vlsi.example.com")
    add_res = client.post(
        f"/api/v1/organizations/{org_a.org_id}/members",
        json={"email": member_email, "role": role.value},
        headers=CSRF_HEADERS,
    )
    assert add_res.status_code == 201, add_res.text
    _logout(client)

    _login(client, member_email)
    # Even if the user owns an unrelated personal org, scoping to Org A must be rejected.
    scoped_with_personal = client.post(
        f"/api/v1/workers/recover?organization_id={org_a.org_id}",
        headers=CSRF_HEADERS,
    )
    assert scoped_with_personal.status_code == 403, scoped_with_personal.text
    assert _snapshot_worker(org_a.worker_id) == WorkerStatus.ONLINE
    assert _snapshot_job(org_a.job_id) == (JobStatus.RUNNING, org_a.worker_id, 0)

    # Remove the personal org membership created by /auth/register so the caller is strictly
    # a non-admin member of Org A; both unscoped and scoped calls must return 403.
    db = get_session_factory()()
    try:
        member_user = db.execute(select(User).where(User.email == member_email)).scalar_one()
        personal_memberships = (
            db.execute(
                select(OrganizationMember).where(
                    OrganizationMember.user_id == member_user.id,
                    OrganizationMember.organization_id != org_a.org_id,
                )
            )
            .scalars()
            .all()
        )
        for membership in personal_memberships:
            db.delete(membership)
        db.commit()
    finally:
        db.close()

    unscoped = client.post("/api/v1/workers/recover", headers=CSRF_HEADERS)
    assert unscoped.status_code == 403, unscoped.text
    scoped = client.post(
        f"/api/v1/workers/recover?organization_id={org_a.org_id}",
        headers=CSRF_HEADERS,
    )
    assert scoped.status_code == 403, scoped.text

    assert _snapshot_worker(org_a.worker_id) == WorkerStatus.ONLINE
    assert _snapshot_job(org_a.job_id) == (JobStatus.RUNNING, org_a.worker_id, 0)


@pytest.mark.security
def test_multi_org_admin_scoped_and_unscoped_recovery_and_audit_log(client: TestClient) -> None:
    org_a = _create_org_with_stale_worker_and_job(
        client, label="a", owner_email="multi-admin@vlsi.example.com", register_owner=True
    )
    org_b = _create_org_with_stale_worker_and_job(
        client, label="b", owner_email="multi-admin@vlsi.example.com", register_owner=False
    )
    _logout(client)
    org_c = _create_org_with_stale_worker_and_job(
        client, label="c", owner_email="owner-c@vlsi.example.com", register_owner=True
    )
    _logout(client)

    # First: scoped to org A only -> B and C remain untouched.
    _login(client, "multi-admin@vlsi.example.com")
    res_a = client.post(
        f"/api/v1/workers/recover?organization_id={org_a.org_id}",
        headers=CSRF_HEADERS,
    )
    assert res_a.status_code == 200, res_a.text
    assert res_a.json()["workers_marked_offline"] == 1
    assert res_a.json()["jobs_requeued"] == 1

    assert _snapshot_worker(org_a.worker_id) == WorkerStatus.OFFLINE
    assert _snapshot_job(org_a.job_id) == (JobStatus.QUEUED, None, 1)
    assert _snapshot_worker(org_b.worker_id) == WorkerStatus.ONLINE
    assert _snapshot_job(org_b.job_id) == (JobStatus.RUNNING, org_b.worker_id, 0)
    assert _snapshot_worker(org_c.worker_id) == WorkerStatus.ONLINE
    assert _snapshot_job(org_c.job_id) == (JobStatus.RUNNING, org_c.worker_id, 0)

    # Re-stale org A so parameterless recovery exercises both A and B together.
    db = get_session_factory()()
    try:
        worker_a = db.get(Worker, org_a.worker_id)
        job_a = db.get(EdaJob, org_a.job_id)
        assert worker_a is not None and job_a is not None
        now = utcnow()
        worker_a.status = WorkerStatus.ONLINE
        worker_a.last_heartbeat_at = now - timedelta(seconds=600)
        job_a.status = JobStatus.RUNNING
        job_a.worker_id = org_a.worker_id
        job_a.retry_count = 0
        job_a.lease_expires_at = now - timedelta(seconds=30)
        db.commit()
    finally:
        db.close()

    res_ab = client.post("/api/v1/workers/recover", headers=CSRF_HEADERS)
    assert res_ab.status_code == 200, res_ab.text
    assert res_ab.json() == {
        "workers_marked_offline": 2,
        "jobs_requeued": 2,
        "jobs_timed_out": 0,
        "jobs_failed": 0,
    }

    assert _snapshot_worker(org_a.worker_id) == WorkerStatus.OFFLINE
    assert _snapshot_job(org_a.job_id) == (JobStatus.QUEUED, None, 1)
    assert _snapshot_worker(org_b.worker_id) == WorkerStatus.OFFLINE
    assert _snapshot_job(org_b.job_id) == (JobStatus.QUEUED, None, 1)
    assert _snapshot_worker(org_c.worker_id) == WorkerStatus.ONLINE
    assert _snapshot_job(org_c.job_id) == (JobStatus.RUNNING, org_c.worker_id, 0)

    db = get_session_factory()()
    try:
        logs = (
            db.execute(
                select(AuditLog)
                .where(AuditLog.action == "worker.recover")
                .order_by(AuditLog.created_at.asc())
            )
            .scalars()
            .all()
        )
        assert len(logs) == 3
        assert logs[0].organization_id == org_a.org_id
        assert logs[0].details_json["organization_ids"] == [str(org_a.org_id)]

        expected_ab = sorted([str(org_a.org_id), str(org_b.org_id)])
        # Multi-org recovery emits one audit row per affected org so each org's admins see it.
        assert {log.organization_id for log in logs[1:]} == {org_a.org_id, org_b.org_id}
        for log in logs[1:]:
            assert log.details_json == {
                "organization_ids": expected_ab,
                "workers_marked_offline": 2,
                "jobs_requeued": 2,
                "jobs_timed_out": 0,
                "jobs_failed": 0,
            }
    finally:
        db.close()


@pytest.mark.security
def test_service_recovery_empty_org_list_fail_closed_and_none_global(client: TestClient) -> None:
    org_a = _create_org_with_stale_worker_and_job(
        client, label="a", owner_email="svc-a@vlsi.example.com"
    )
    _logout(client)
    org_b = _create_org_with_stale_worker_and_job(
        client, label="b", owner_email="svc-b@vlsi.example.com"
    )
    _logout(client)
    global_worker_id = _create_stale_global_worker()

    db = get_session_factory()()
    try:
        empty_summary = recover_stale_jobs_and_workers(db, organization_ids=[])
        db.commit()
        assert empty_summary == {
            "workers_marked_offline": 0,
            "jobs_requeued": 0,
            "jobs_timed_out": 0,
            "jobs_failed": 0,
        }
        assert _snapshot_worker(org_a.worker_id) == WorkerStatus.ONLINE
        assert _snapshot_job(org_a.job_id)[0] == JobStatus.RUNNING
        assert _snapshot_worker(org_b.worker_id) == WorkerStatus.ONLINE
        assert _snapshot_job(org_b.job_id)[0] == JobStatus.RUNNING
        assert _snapshot_worker(global_worker_id) == WorkerStatus.ONLINE

        global_summary = recover_stale_jobs_and_workers(db, organization_ids=None)
        db.commit()
        assert global_summary == {
            "workers_marked_offline": 3,
            "jobs_requeued": 2,
            "jobs_timed_out": 0,
            "jobs_failed": 0,
        }
        assert _snapshot_worker(org_a.worker_id) == WorkerStatus.OFFLINE
        assert _snapshot_job(org_a.job_id) == (JobStatus.QUEUED, None, 1)
        assert _snapshot_worker(org_b.worker_id) == WorkerStatus.OFFLINE
        assert _snapshot_job(org_b.job_id) == (JobStatus.QUEUED, None, 1)
        assert _snapshot_worker(global_worker_id) == WorkerStatus.OFFLINE
    finally:
        db.close()


@pytest.mark.security
@pytest.mark.parametrize("mutation", ["cancel", "reassign"])
def test_worker_upload_artifact_rechecks_ownership_and_terminal_state_after_read(
    isolated_env: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
    mutation: str,
) -> None:
    app = isolated_env["app"]
    storage = isolated_env["storage"]
    assert isinstance(storage, LocalStorageBackend)

    with TestClient(app) as client:  # type: ignore[arg-type]
        org = _create_org_with_stale_worker_and_job(
            client, label="up", owner_email="upload-owner@vlsi.example.com"
        )
        other_prov = client.post(
            "/api/v1/workers/provision",
            json={
                "organization_id": str(org.org_id),
                "name": "worker-other",
                "hostname": "other.local",
            },
            headers=CSRF_HEADERS,
        )
        assert other_prov.status_code == 201, other_prov.text
        other_worker_id = uuid.UUID(other_prov.json()["worker"]["id"])

        storage_before = _list_storage_files(storage)
        orig_read = UploadFile.read
        mutated = False

        async def _read_with_race(self: UploadFile, size: int = -1) -> bytes:
            nonlocal mutated
            if not mutated:
                mutated = True
                race_db = get_session_factory()()
                try:
                    job = race_db.get(EdaJob, org.job_id)
                    assert job is not None
                    if mutation == "cancel":
                        job.status = JobStatus.CANCELLED
                        job.finished_at = utcnow()
                    else:
                        job.worker_id = other_worker_id
                    race_db.commit()
                finally:
                    race_db.close()
            return await orig_read(self, size)

        monkeypatch.setattr(UploadFile, "read", _read_with_race)

        worker_headers = {
            "X-Worker-Token": org.worker_token,
            "X-Job-Fencing-Token": org.fencing_token,
        }
        res = client.post(
            f"/api/v1/workers/jobs/{org.job_id}/artifacts",
            files={"file": ("report.json", b'{"ok": true}', "application/json")},
            data={"artifact_type": "reference_report"},
            headers=worker_headers,
        )
        assert mutated is True
        if mutation == "cancel":
            assert res.status_code == 409, res.text
            assert res.json()["error"]["code"] == "JOB_TERMINAL"
        else:
            assert res.status_code == 403, res.text
            assert res.json()["error"]["code"] == "FORBIDDEN"

        db = get_session_factory()()
        try:
            artifacts = (
                db.execute(select(Artifact).where(Artifact.job_id == org.job_id)).scalars().all()
            )
            assert artifacts == []
        finally:
            db.close()

        assert _list_storage_files(storage) == storage_before

        # Post-cancellation/transfer event and status routes also reject stale worker writes.
        ev_res = client.post(
            f"/api/v1/workers/jobs/{org.job_id}/events",
            json={"event_type": "LOG", "level": "INFO", "message": "late log"},
            headers=worker_headers,
        )
        st_res = client.post(
            f"/api/v1/workers/jobs/{org.job_id}/status",
            json={"status": "SUCCESS", "result_json": {"late": True}},
            headers=worker_headers,
        )
        expected_status = 409 if mutation == "cancel" else 403
        expected_code = "JOB_TERMINAL" if mutation == "cancel" else "FORBIDDEN"
        assert ev_res.status_code == expected_status, ev_res.text
        assert ev_res.json()["error"]["code"] == expected_code
        assert st_res.status_code == expected_status, st_res.text
        assert st_res.json()["error"]["code"] == expected_code


@pytest.mark.security
def test_http_worker_aba_fencing_rejects_stale_same_worker_token(client: TestClient) -> None:
    """Same worker W1 reclaiming after timeout gets a new token; attempt-0 token is rejected."""
    register_and_login(client, "aba-fence@vlsi.example.com", "ABA Owner")
    org_id = client.get("/api/v1/organizations").json()["items"][0]["id"]
    proj = client.post(
        "/api/v1/projects",
        json={"organization_id": org_id, "name": "ABA Fence Chip"},
        headers=CSRF_HEADERS,
    ).json()
    rev = client.post(
        f"/api/v1/projects/{proj['id']}/revisions",
        json={"label": "r1"},
        headers=CSRF_HEADERS,
    ).json()
    up = client.post(
        f"/api/v1/revisions/{rev['id']}/files",
        files={"file": ("top.sv", b"module top; endmodule\n", "text/plain")},
        data={"relative_path": "rtl/top.sv"},
        headers=CSRF_HEADERS,
    )
    assert up.status_code == 201, up.text
    file_id = up.json()["id"]
    seal = client.post(f"/api/v1/revisions/{rev['id']}/seal", headers=CSRF_HEADERS)
    assert seal.status_code == 200, seal.text

    job = client.post(
        "/api/v1/jobs",
        json={
            "project_id": proj["id"],
            "revision_id": rev["id"],
            "job_type": "REFERENCE",
            "target_worker_type": "SELF_HOSTED",
        },
        headers=CSRF_HEADERS,
    ).json()
    job_id = job["id"]

    prov = client.post(
        "/api/v1/workers/provision",
        json={"organization_id": org_id, "name": "aba-w1", "hostname": "aba-w1.local"},
        headers=CSRF_HEADERS,
    ).json()
    w1_token = {"X-Worker-Token": prov["worker_token"]}
    assert (
        client.post(
            "/api/v1/workers/register",
            json={"name": "aba-w1", "hostname": "aba-w1.local"},
            headers=w1_token,
        ).status_code
        == 200
    )

    claim_0 = client.post("/api/v1/workers/jobs/claim", headers=w1_token)
    assert claim_0.status_code == 200, claim_0.text
    token_0 = claim_0.json()["fencing_token"]
    assert token_0

    # Expire attempt 0 lease and recover -> requeues with retry_count=1.
    db = get_session_factory()()
    try:
        orm_job = db.get(EdaJob, uuid.UUID(job_id))
        assert orm_job is not None
        orm_job.lease_expires_at = utcnow() - timedelta(seconds=30)
        db.commit()
    finally:
        db.close()

    rec = client.post("/api/v1/workers/recover", headers=CSRF_HEADERS)
    assert rec.status_code == 200, rec.text
    assert rec.json()["jobs_requeued"] == 1

    # SAME worker W1 reclaims on retry_count=1 and receives distinct token_1.
    claim_1 = client.post("/api/v1/workers/jobs/claim", headers=w1_token)
    assert claim_1.status_code == 200, claim_1.text
    token_1 = claim_1.json()["fencing_token"]
    assert token_1 and token_1 != token_0

    # Stale token_0 AND missing token must return 409 STALE_JOB_LEASE across all endpoints.
    for bad_headers in (w1_token, {**w1_token, "X-Job-Fencing-Token": token_0}):
        dl = client.get(f"/api/v1/workers/jobs/{job_id}/files/{file_id}", headers=bad_headers)
        ev = client.post(
            f"/api/v1/workers/jobs/{job_id}/events",
            json={"event_type": "LOG", "level": "INFO", "message": "stale attempt 0"},
            headers=bad_headers,
        )
        st = client.post(
            f"/api/v1/workers/jobs/{job_id}/status",
            json={"status": "RUNNING"},
            headers=bad_headers,
        )
        art = client.post(
            f"/api/v1/workers/jobs/{job_id}/artifacts",
            files={"file": ("stale.json", b'{"stale":true}', "application/json")},
            data={"artifact_type": "reference_report"},
            headers=bad_headers,
        )
        for res in (dl, ev, st, art):
            assert res.status_code == 409, res.text
            assert res.json()["error"]["code"] == "STALE_JOB_LEASE"

    # Attempt 1 with valid token_1 proceeds normally.
    valid_headers = {**w1_token, "X-Job-Fencing-Token": token_1}
    assert (
        client.get(
            f"/api/v1/workers/jobs/{job_id}/files/{file_id}", headers=valid_headers
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/v1/workers/jobs/{job_id}/status",
            json={"status": "RUNNING"},
            headers=valid_headers,
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/v1/workers/jobs/{job_id}/artifacts",
            files={"file": ("ok.json", b'{"attempt":1}', "application/json")},
            data={"artifact_type": "reference_report"},
            headers=valid_headers,
        ).status_code
        == 201
    )
    assert (
        client.post(
            f"/api/v1/workers/jobs/{job_id}/status",
            json={"status": "SUCCESS", "result_json": {"attempt": 1}},
            headers=valid_headers,
        ).status_code
        == 200
    )
