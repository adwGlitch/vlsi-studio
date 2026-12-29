"""Comprehensive M1 backend API acceptance and negative tests."""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import uuid
from datetime import timedelta
from pathlib import Path

from apps.api.tests.conftest import CSRF_HEADERS, register_and_login
from fastapi.testclient import TestClient

from app.database import get_session_factory, utcnow
from app.models import DesignRevision, EdaJob, JobStatus, Worker, WorkerStatus
from app.services.job_service import execute_reference_job_inline, recover_stale_jobs_and_workers


def test_health_readiness_metrics_and_engines(client: TestClient) -> None:
    h = client.get("/api/v1/health")
    assert h.status_code == 200
    assert h.json()["status"] == "ok"
    assert "X-Request-ID" in h.headers
    assert h.headers["X-Content-Type-Options"] == "nosniff"

    # Readiness checks DB, storage, and redis (503 expected when Redis is absent)
    r = client.get("/api/v1/health/ready")
    assert r.status_code in (200, 503)
    assert "database" in r.json()["dependencies"]
    assert r.json()["dependencies"]["database"]["status"] == "ok"
    assert r.json()["dependencies"]["storage"]["status"] == "ok"

    m = client.get("/api/v1/metrics")
    assert m.status_code == 200
    assert "vlsi_users_total" in m.text

    e = client.get("/api/v1/engines")
    assert e.status_code == 200
    ids = {item["engine_id"] for item in e.json()}
    assert {
        "yosys",
        "openroad",
        "icarus",
        "verilator",
        "openlane",
        "symbiyosys",
        "klayout",
        "magic",
    }.issubset(ids)


def test_alembic_upgrade_downgrade_from_zero(tmp_path: Path) -> None:
    api_dir = Path(__file__).resolve().parents[1]
    db_path = tmp_path / "alembic_check.sqlite3"
    env = os.environ.copy()
    env["VLSI_DATABASE_URL"] = f"sqlite:///{db_path.as_posix()}"
    env["PYTHONPATH"] = f"{api_dir}{os.pathsep}{api_dir.parents[1] / 'workers' / 'common'}"

    up = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=api_dir,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert up.returncode == 0, up.stderr

    down = subprocess.run(
        [sys.executable, "-m", "alembic", "downgrade", "base"],
        cwd=api_dir,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert down.returncode == 0, down.stderr

    reup = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=api_dir,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert reup.returncode == 0, reup.stderr


def test_auth_cookies_refresh_rotation_and_logout(client: TestClient) -> None:
    # Unauthenticated /me rejected
    assert client.get("/api/v1/auth/me").status_code == 401

    user = register_and_login(client, "alice@vlsi.example.com", "Alice Engineer")
    assert user["email"] == "alice@vlsi.example.com"
    assert "vlsi_access_token" in client.cookies

    # Duplicate email rejected
    dup = client.post(
        "/api/v1/auth/register",
        json={
            "email": "alice@vlsi.example.com",
            "full_name": "Alice Dup",
            "password": "StrongPass#2026",
        },
        headers=CSRF_HEADERS,
    )
    assert dup.status_code == 409

    me = client.get("/api/v1/auth/me")
    assert me.status_code == 200
    assert me.json()["full_name"] == "Alice Engineer"

    # Refresh rotates refresh token
    old_rt = client.cookies.get("vlsi_refresh_token")
    ref = client.post("/api/v1/auth/refresh", headers=CSRF_HEADERS)
    assert ref.status_code == 200
    new_rt = client.cookies.get("vlsi_refresh_token")
    assert new_rt != old_rt

    # Old refresh token is revoked and rejected
    client.cookies.set("vlsi_refresh_token", str(old_rt), path="/api/v1/auth")
    bad_ref = client.post("/api/v1/auth/refresh", headers=CSRF_HEADERS)
    assert bad_ref.status_code == 401

    # Logout clears cookies and invalidates session
    client.cookies.set("vlsi_refresh_token", str(new_rt), path="/api/v1/auth")
    lo = client.post("/api/v1/auth/logout", headers=CSRF_HEADERS)
    assert lo.status_code == 204
    assert client.get("/api/v1/auth/me").status_code == 401

    # Invalid login rejected
    bad_login = client.post(
        "/api/v1/auth/login",
        json={"email": "alice@vlsi.example.com", "password": "WrongPassword!"},
        headers=CSRF_HEADERS,
    )
    assert bad_login.status_code == 401

    # Valid login works
    ok_login = client.post(
        "/api/v1/auth/login",
        json={"email": "alice@vlsi.example.com", "password": "StrongPass#2026"},
        headers=CSRF_HEADERS,
    )
    assert ok_login.status_code == 200


def test_project_revision_file_immutability_and_job_lifecycle(client: TestClient) -> None:
    register_and_login(client, "owner@vlsi.example.com", "Owner Eng")
    orgs = client.get("/api/v1/organizations").json()["items"]
    assert len(orgs) == 1
    org_id = orgs[0]["id"]

    # SKY130 open PDK preset seeded
    pdks = client.get("/api/v1/pdks").json()
    assert any(p["slug"] == "sky130_fd_sc_hd" for p in pdks)

    # Create project
    proj_res = client.post(
        "/api/v1/projects",
        json={
            "organization_id": org_id,
            "name": "ALU 32-bit Core",
            "top_module": "alu32",
            "default_pdk_id": pdks[0]["id"],
            "description": "Reference M1 project snapshot test",
        },
        headers=CSRF_HEADERS,
    )
    assert proj_res.status_code == 201
    proj_id = proj_res.json()["id"]

    # Create revision
    rev_res = client.post(
        f"/api/v1/projects/{proj_id}/revisions",
        json={"label": "rev-001", "description": "Initial RTL import"},
        headers=CSRF_HEADERS,
    )
    assert rev_res.status_code == 201
    rev_id = rev_res.json()["id"]
    assert rev_res.json()["status"] == "OPEN"

    # Submitting job on OPEN revision rejected
    open_job = client.post(
        "/api/v1/jobs",
        json={"project_id": proj_id, "revision_id": rev_id, "job_type": "REFERENCE"},
        headers=CSRF_HEADERS,
    )
    assert open_job.status_code == 409

    # Upload RTL file
    rtl_bytes = (
        b"module alu32(input logic [31:0] a, b, output logic [31:0] y);\n"
        b"  assign y = a + b;\n"
        b"endmodule\n"
    )
    expected_sha = hashlib.sha256(rtl_bytes).hexdigest()
    up = client.post(
        f"/api/v1/revisions/{rev_id}/files",
        files={"file": ("alu32.sv", rtl_bytes, "text/plain")},
        data={"relative_path": "rtl/alu32.sv"},
        headers=CSRF_HEADERS,
    )
    assert up.status_code == 201
    file_id = up.json()["id"]
    assert up.json()["sha256_hash"] == expected_sha

    # Duplicate path rejected
    dup_up = client.post(
        f"/api/v1/revisions/{rev_id}/files",
        files={"file": ("alu32.sv", rtl_bytes, "text/plain")},
        data={"relative_path": "rtl/alu32.sv"},
        headers=CSRF_HEADERS,
    )
    assert dup_up.status_code == 409

    # Download file and verify checksum header
    dl = client.get(f"/api/v1/files/{file_id}/download")
    assert dl.status_code == 200
    assert dl.content == rtl_bytes
    assert dl.headers["X-Content-SHA256"] == expected_sha

    # Seal revision -> immutable
    seal = client.post(f"/api/v1/revisions/{rev_id}/seal", headers=CSRF_HEADERS)
    assert seal.status_code == 200
    assert seal.json()["status"] == "SEALED"
    assert seal.json()["manifest_hash"] and len(seal.json()["manifest_hash"]) == 64

    # Upload to sealed revision rejected
    blocked = client.post(
        f"/api/v1/revisions/{rev_id}/files",
        files={"file": ("extra.sv", b"module x; endmodule\n", "text/plain")},
        data={"relative_path": "rtl/extra.sv"},
        headers=CSRF_HEADERS,
    )
    assert blocked.status_code == 409

    # ORM-level immutability guard blocks modification/deletion of sealed revision
    db = get_session_factory()()
    try:
        orm_rev = db.get(DesignRevision, uuid.UUID(rev_id))
        assert orm_rev is not None
        orm_rev.label = "mutated"
        try:
            db.commit()
            raise AssertionError("Sealed revision mutation must fail")
        except ValueError:
            db.rollback()
    finally:
        db.close()

    # Planned job type rejected with 501
    planned = client.post(
        "/api/v1/jobs",
        json={"project_id": proj_id, "revision_id": rev_id, "job_type": "SYNTHESIS"},
        headers=CSRF_HEADERS,
    )
    assert planned.status_code == 501

    # Submit REFERENCE job with idempotency key
    j1 = client.post(
        "/api/v1/jobs",
        json={
            "project_id": proj_id,
            "revision_id": rev_id,
            "job_type": "REFERENCE",
            "idempotency_key": "run-key-001",
        },
        headers=CSRF_HEADERS,
    )
    assert j1.status_code == 201
    job_id = j1.json()["id"]

    # Duplicate idempotent submission returns existing job
    j2 = client.post(
        "/api/v1/jobs",
        json={
            "project_id": proj_id,
            "revision_id": rev_id,
            "job_type": "REFERENCE",
            "idempotency_key": "run-key-001",
        },
        headers=CSRF_HEADERS,
    )
    assert j2.status_code == 200
    assert j2.headers.get("X-Idempotent-Replay") == "true"
    assert j2.json()["id"] == job_id

    # Execute reference job inline (simulating Celery worker)
    db = get_session_factory()()
    try:
        executed = execute_reference_job_inline(db, uuid.UUID(job_id))
        assert executed.status == JobStatus.SUCCESS
    finally:
        db.close()

    # Inspect events & logs
    events = client.get(f"/api/v1/jobs/{job_id}/events")
    assert events.status_code == 200
    ev_types = [e["event_type"] for e in events.json()]
    assert "QUEUED" in ev_types and "STARTED" in ev_types and "COMPLETED" in ev_types

    # Inspect & download artifact with checksum verification
    artifacts = client.get(f"/api/v1/jobs/{job_id}/artifacts")
    assert artifacts.status_code == 200
    assert len(artifacts.json()) == 1
    art = artifacts.json()[0]
    art_dl = client.get(f"/api/v1/artifacts/{art['id']}/download")
    assert art_dl.status_code == 200
    assert hashlib.sha256(art_dl.content).hexdigest() == art["sha256_hash"]
    assert art_dl.headers["X-Content-SHA256"] == art["sha256_hash"]

    # Cannot cancel already SUCCESS job (invalid transition)
    bad_cancel = client.post(f"/api/v1/jobs/{job_id}/cancel", headers=CSRF_HEADERS)
    assert bad_cancel.status_code == 409

    # Dashboard summary reflects everything
    dash = client.get("/api/v1/dashboard/summary")
    assert dash.status_code == 200
    assert dash.json()["total_projects"] == 1
    assert dash.json()["total_revisions"] == 1
    assert dash.json()["jobs_by_status"]["SUCCESS"] == 1


def test_stale_worker_recovery_and_timeout(client: TestClient) -> None:
    register_and_login(client, "ops@vlsi.example.com", "Ops Engineer")
    org_id = client.get("/api/v1/organizations").json()["items"][0]["id"]
    proj = client.post(
        "/api/v1/projects",
        json={"organization_id": org_id, "name": "Recovery Test"},
        headers=CSRF_HEADERS,
    ).json()
    rev = client.post(
        f"/api/v1/projects/{proj['id']}/revisions",
        json={"label": "v1", "auto_seal": True},
        headers=CSRF_HEADERS,
    ).json()
    job_requeue = client.post(
        "/api/v1/jobs",
        json={"project_id": proj["id"], "revision_id": rev["id"], "job_type": "REFERENCE"},
        headers=CSRF_HEADERS,
    ).json()
    job_timeout = client.post(
        "/api/v1/jobs",
        json={
            "project_id": proj["id"],
            "revision_id": rev["id"],
            "job_type": "REFERENCE",
            "timeout_seconds": 10,
        },
        headers=CSRF_HEADERS,
    ).json()

    prov = client.post(
        "/api/v1/workers/provision",
        json={"organization_id": org_id, "name": "crash-node", "hostname": "node-1"},
        headers=CSRF_HEADERS,
    ).json()
    wid = uuid.UUID(prov["worker"]["id"])

    db = get_session_factory()()
    try:
        worker = db.get(Worker, wid)
        assert worker is not None
        worker.status = WorkerStatus.ONLINE
        worker.last_heartbeat_at = utcnow() - timedelta(seconds=300)

        j1 = db.get(EdaJob, uuid.UUID(job_requeue["id"]))
        j2 = db.get(EdaJob, uuid.UUID(job_timeout["id"]))
        assert j1 is not None and j2 is not None
        j1.status = JobStatus.RUNNING
        j1.worker_id = wid
        j1.started_at = utcnow() - timedelta(seconds=10)
        j1.lease_expires_at = utcnow() - timedelta(seconds=5)

        j2.status = JobStatus.RUNNING
        j2.worker_id = wid
        j2.started_at = utcnow() - timedelta(seconds=60)
        j2.lease_expires_at = utcnow() + timedelta(seconds=60)
        db.commit()

        summary = recover_stale_jobs_and_workers(db)
        db.commit()
        assert summary["workers_marked_offline"] == 1
        assert summary["jobs_requeued"] == 1
        assert summary["jobs_timed_out"] == 1
        assert j1.status == JobStatus.QUEUED
        assert j1.retry_count == 1
        assert j2.status == JobStatus.TIMEOUT
    finally:
        db.close()
