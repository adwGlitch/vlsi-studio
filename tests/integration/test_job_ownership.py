"""Regression tests for atomic job ownership and duplicate-execution prevention."""

from __future__ import annotations

import os
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from apps.api.tests.conftest import CSRF_HEADERS, register_and_login
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.database import Base, build_engine, get_session_factory, utcnow
from app.errors import AppError
from app.models import (
    Artifact,
    DesignRevision,
    EdaJob,
    JobEvent,
    JobEventType,
    JobStatus,
    JobType,
    Organization,
    OrganizationMember,
    Project,
    RevisionStatus,
    Role,
    SourceFile,
    User,
    Worker,
    WorkerStatus,
    WorkerType,
)
from app.security.passwords import hash_token
from app.services.job_service import (
    claim_next_job,
    execute_reference_job_inline,
    recover_stale_jobs_and_workers,
    store_job_artifact,
    submit_job,
    transition_job_status,
)
from app.services.storage import LocalStorageBackend, set_storage_override
from reference_worker import task as ref_task


def _seed_project_and_job(
    client: TestClient,
    *,
    email: str = "owner@vlsi.example.com",
    target_worker_type: str | None = None,
    worker_count: int = 1,
) -> tuple[uuid.UUID, list[uuid.UUID]]:
    register_and_login(client, email, "Owner Eng")
    org_id = client.get("/api/v1/organizations").json()["items"][0]["id"]
    proj = client.post(
        "/api/v1/projects",
        json={"organization_id": org_id, "name": "Ownership Test Chip"},
        headers=CSRF_HEADERS,
    ).json()
    rev = client.post(
        f"/api/v1/projects/{proj['id']}/revisions",
        json={"label": "r1"},
        headers=CSRF_HEADERS,
    ).json()
    rtl = b"module top(input logic clk, output logic q);\n  assign q = clk;\nendmodule\n"
    up = client.post(
        f"/api/v1/revisions/{rev['id']}/files",
        files={"file": ("top.sv", rtl, "text/plain")},
        data={"relative_path": "rtl/top.sv"},
        headers=CSRF_HEADERS,
    )
    assert up.status_code == 201, up.text
    seal = client.post(f"/api/v1/revisions/{rev['id']}/seal", headers=CSRF_HEADERS)
    assert seal.status_code == 200, seal.text

    payload: dict[str, Any] = {
        "project_id": proj["id"],
        "revision_id": rev["id"],
        "job_type": "REFERENCE",
    }
    if target_worker_type is not None:
        payload["target_worker_type"] = target_worker_type
    job_res = client.post("/api/v1/jobs", json=payload, headers=CSRF_HEADERS)
    assert job_res.status_code == 201, job_res.text
    job_id = uuid.UUID(job_res.json()["id"])

    worker_ids: list[uuid.UUID] = []
    for idx in range(worker_count):
        prov = client.post(
            "/api/v1/workers/provision",
            json={
                "organization_id": org_id,
                "name": f"lab-node-{idx + 1}",
                "hostname": f"node-{idx + 1}.local",
            },
            headers=CSRF_HEADERS,
        )
        assert prov.status_code == 201, prov.text
        reg = client.post(
            "/api/v1/workers/register",
            json={
                "name": f"lab-node-{idx + 1}",
                "hostname": f"node-{idx + 1}.local",
            },
            headers={"X-Worker-Token": prov.json()["worker_token"]},
        )
        assert reg.status_code == 200, reg.text
        worker_ids.append(uuid.UUID(prov.json()["worker"]["id"]))

    return job_id, worker_ids


def _count_artifacts(job_id: uuid.UUID) -> int:
    db = get_session_factory()()
    try:
        rows = db.execute(select(Artifact).where(Artifact.job_id == job_id)).scalars().all()
        return len(rows)
    finally:
        db.close()


def _job_events(job_id: uuid.UUID) -> list[JobEvent]:
    db = get_session_factory()()
    try:
        return list(
            db.execute(
                select(JobEvent)
                .where(JobEvent.job_id == job_id)
                .order_by(JobEvent.sequence_number.asc())
            )
            .scalars()
            .all()
        )
    finally:
        db.close()


@pytest.mark.integration
def test_celery_claims_unpinned_job_first_blocks_worker_claim(client: TestClient) -> None:
    job_id, [worker_id] = _seed_project_and_job(client, target_worker_type=None)
    session_factory = get_session_factory()

    db = session_factory()
    try:
        executed = execute_reference_job_inline(db, job_id)
        assert executed.status == JobStatus.SUCCESS
        assert executed.worker_id is None
    finally:
        db.close()

    worker_db = session_factory()
    try:
        worker = worker_db.get(Worker, worker_id)
        assert worker is not None
        assert claim_next_job(worker_db, worker) is None
    finally:
        worker_db.close()

    assert _count_artifacts(job_id) == 1
    ev_types = [e.event_type for e in _job_events(job_id)]
    assert ev_types.count(JobEventType.CLAIMED) == 1
    assert ev_types.count(JobEventType.COMPLETED) == 1


@pytest.mark.integration
@pytest.mark.parametrize("start_running", [False, True])
def test_worker_claims_unpinned_job_first_blocks_celery_execution(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    start_running: bool,
) -> None:
    job_id, [worker_id] = _seed_project_and_job(client, target_worker_type=None)
    session_factory = get_session_factory()

    worker_db = session_factory()
    try:
        worker = worker_db.get(Worker, worker_id)
        assert worker is not None
        claimed = claim_next_job(worker_db, worker)
        assert claimed is not None
        assert claimed.id == job_id
        assert claimed.status == JobStatus.CLAIMED
        assert claimed.worker_id == worker_id
        if start_running:
            transition_job_status(worker_db, claimed, target_status=JobStatus.RUNNING)
        worker_db.commit()
    finally:
        worker_db.close()

    run_calls = 0
    real_run = ref_task.run_manifest_digest

    def _counting_run(*args: Any, **kwargs: Any) -> ref_task.ReferenceExecutionResult:
        nonlocal run_calls
        run_calls += 1
        return real_run(*args, **kwargs)

    monkeypatch.setattr(ref_task, "run_manifest_digest", _counting_run)

    events_before = [(e.event_type, e.sequence_number) for e in _job_events(job_id)]
    celery_db = session_factory()
    try:
        result = execute_reference_job_inline(celery_db, job_id)
        expected_status = JobStatus.RUNNING if start_running else JobStatus.CLAIMED
        assert result.status == expected_status
        assert result.worker_id == worker_id
    finally:
        celery_db.close()

    assert run_calls == 0
    assert _count_artifacts(job_id) == 0
    assert [(e.event_type, e.sequence_number) for e in _job_events(job_id)] == events_before

    # Original worker remains sole owner and finishes cleanly with exactly one artifact.
    finish_db = session_factory()
    try:
        job = finish_db.get(EdaJob, job_id)
        assert job is not None
        assert job.worker_id == worker_id
        if job.status == JobStatus.CLAIMED:
            transition_job_status(
                finish_db, job, target_status=JobStatus.RUNNING, worker_id=worker_id
            )
        store_job_artifact(
            finish_db,
            job=job,
            name="reference-report.json",
            data=b'{"ok": true}',
            content_type="application/json",
            artifact_type="reference_report",
        )
        transition_job_status(
            finish_db,
            job,
            target_status=JobStatus.SUCCESS,
            worker_id=worker_id,
            result_json={"owner": "self_hosted"},
        )
        finish_db.commit()
    finally:
        finish_db.close()

    assert _count_artifacts(job_id) == 1
    ev_types = [e.event_type for e in _job_events(job_id)]
    assert ev_types.count(JobEventType.COMPLETED) == 1


@pytest.mark.integration
def test_celery_refuses_self_hosted_pinned_job(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    job_id, [worker_id] = _seed_project_and_job(client, target_worker_type="SELF_HOSTED")
    session_factory = get_session_factory()

    called = False

    def _fail_if_called(*args: Any, **kwargs: Any) -> ref_task.ReferenceExecutionResult:
        nonlocal called
        called = True
        raise AssertionError("Celery must not execute a SELF_HOSTED-pinned job")

    monkeypatch.setattr(ref_task, "run_manifest_digest", _fail_if_called)

    db = session_factory()
    try:
        result = execute_reference_job_inline(db, job_id)
        assert result.status == JobStatus.QUEUED
        assert result.worker_id is None
    finally:
        db.close()

    assert not called
    assert _count_artifacts(job_id) == 0
    assert [e.event_type for e in _job_events(job_id)] == [JobEventType.QUEUED]

    # Self-hosted worker can still claim it cleanly.
    worker_db = session_factory()
    try:
        worker = worker_db.get(Worker, worker_id)
        assert worker is not None
        claimed = claim_next_job(worker_db, worker)
        assert claimed is not None
        assert claimed.id == job_id
        worker_db.commit()
    finally:
        worker_db.close()


@pytest.mark.integration
def test_repeated_sequential_and_concurrent_dispatch_runs_once(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    job_id, _ = _seed_project_and_job(client, target_worker_type=None)
    session_factory = get_session_factory()

    # Nonexistent job still raises 404.
    missing_db = session_factory()
    try:
        with pytest.raises(AppError) as exc_info:
            execute_reference_job_inline(missing_db, uuid.uuid4())
        assert exc_info.value.status_code == 404
    finally:
        missing_db.close()

    call_lock = threading.Lock()
    run_calls = 0
    real_run = ref_task.run_manifest_digest

    def _counting_run(*args: Any, **kwargs: Any) -> ref_task.ReferenceExecutionResult:
        nonlocal run_calls
        with call_lock:
            run_calls += 1
        return real_run(*args, **kwargs)

    monkeypatch.setattr(ref_task, "run_manifest_digest", _counting_run)

    barrier = threading.Barrier(2)

    def _dispatch() -> JobStatus:
        db = session_factory()
        try:
            barrier.wait(timeout=5)
            job = execute_reference_job_inline(db, job_id)
            return job.status
        finally:
            db.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = list(pool.map(lambda _: _dispatch(), range(2)))

    assert all(s in (JobStatus.CLAIMED, JobStatus.RUNNING, JobStatus.SUCCESS) for s in statuses)

    # Sequential replay after completion must also be a strict no-op.
    replay_db = session_factory()
    try:
        replayed = execute_reference_job_inline(replay_db, job_id)
        assert replayed.status == JobStatus.SUCCESS
    finally:
        replay_db.close()

    assert run_calls == 1
    assert _count_artifacts(job_id) == 1
    ev_types = [e.event_type for e in _job_events(job_id)]
    assert ev_types.count(JobEventType.CLAIMED) == 1
    assert ev_types.count(JobEventType.STARTED) == 1
    assert ev_types.count(JobEventType.COMPLETED) == 1


@pytest.mark.integration
def test_two_workers_concurrently_claim_same_job(client: TestClient) -> None:
    job_id, [worker_a_id, worker_b_id] = _seed_project_and_job(
        client, target_worker_type="SELF_HOSTED", worker_count=2
    )
    session_factory = get_session_factory()
    barrier = threading.Barrier(2)

    def _claim(wid: uuid.UUID) -> uuid.UUID | None:
        db = session_factory()
        try:
            worker = db.get(Worker, wid)
            assert worker is not None
            # Release SQLite DEFERRED read snapshot before the barrier so upgrade races don't occur.
            db.expunge(worker)
            db.rollback()
            barrier.wait(timeout=5)
            claimed = claim_next_job(db, worker)
            db.commit()
            return claimed.id if claimed is not None else None
        finally:
            db.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(_claim, [worker_a_id, worker_b_id]))

    winners = [r for r in results if r is not None]
    assert winners == [job_id]
    assert results.count(None) == 1

    ev_types = [e.event_type for e in _job_events(job_id)]
    assert ev_types.count(JobEventType.CLAIMED) == 1


@pytest.mark.integration
def test_stale_worker_wakeup_cannot_overwrite_reclaimed_job(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    job_id, [worker_a_id, worker_b_id] = _seed_project_and_job(
        client, target_worker_type="SELF_HOSTED", worker_count=2
    )
    session_factory = get_session_factory()

    entered_exec = threading.Event()
    release_exec = threading.Event()
    real_run = ref_task.run_manifest_digest

    def _gated_run(*args: Any, **kwargs: Any) -> ref_task.ReferenceExecutionResult:
        if not entered_exec.is_set():
            entered_exec.set()
            assert release_exec.wait(timeout=10), "Timed out waiting to release stale worker"
        return real_run(*args, **kwargs)

    monkeypatch.setattr(ref_task, "run_manifest_digest", _gated_run)

    def _run_stale_worker_a() -> JobStatus:
        db = session_factory()
        try:
            worker_a = db.get(Worker, worker_a_id)
            assert worker_a is not None
            return execute_reference_job_inline(db, job_id, worker=worker_a).status
        finally:
            db.close()

    with ThreadPoolExecutor(max_workers=1) as pool:
        fut_a = pool.submit(_run_stale_worker_a)
        assert entered_exec.wait(timeout=10), "Worker A never entered execution"

        # Expire Worker A's lease and run recovery.
        ops_db = session_factory()
        try:
            job = ops_db.get(EdaJob, job_id)
            assert job is not None
            assert job.status == JobStatus.RUNNING
            assert job.worker_id == worker_a_id
            job.lease_expires_at = utcnow() - timedelta(seconds=30)
            ops_db.commit()

            summary = recover_stale_jobs_and_workers(ops_db)
            ops_db.commit()
            assert summary["jobs_requeued"] == 1
        finally:
            ops_db.close()

        # Worker B claims and finishes the requeued job cleanly.
        b_db = session_factory()
        try:
            worker_b = b_db.get(Worker, worker_b_id)
            assert worker_b is not None
            finished_b = execute_reference_job_inline(b_db, job_id, worker=worker_b)
            assert finished_b.status == JobStatus.SUCCESS
            assert finished_b.worker_id == worker_b_id
            assert finished_b.retry_count == 1
            b_result = dict(finished_b.result_json or {})
        finally:
            b_db.close()

        events_before_wakeup = [
            (e.sequence_number, e.event_type, e.worker_id) for e in _job_events(job_id)
        ]

        # Wake up stale Worker A; it must not append logs, store artifacts, or change state.
        release_exec.set()
        stale_return_status = fut_a.result(timeout=10)
        assert stale_return_status == JobStatus.SUCCESS

    assert _count_artifacts(job_id) == 1
    events_after_wakeup = [
        (e.sequence_number, e.event_type, e.worker_id) for e in _job_events(job_id)
    ]
    assert events_after_wakeup == events_before_wakeup

    verify_db = session_factory()
    try:
        final_job = verify_db.get(EdaJob, job_id)
        assert final_job is not None
        assert final_job.status == JobStatus.SUCCESS
        assert final_job.worker_id == worker_b_id
        assert final_job.retry_count == 1
        assert final_job.result_json == b_result
    finally:
        verify_db.close()


@pytest.mark.integration
def test_stale_celery_none_owner_aba_cannot_overwrite_retry(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ABA fencing: slow Celery (worker_id=None) cannot overwrite retry claimed by Celery."""
    from reference_worker import task as ref_task

    job_id, _ = _seed_project_and_job(client, target_worker_type=None, worker_count=0)
    session_factory = get_session_factory()
    entered_exec = threading.Event()
    release_exec = threading.Event()
    orig_run = ref_task.run_manifest_digest
    call_count = 0
    call_lock = threading.Lock()

    def _gated_run(**kwargs: Any) -> Any:
        nonlocal call_count
        with call_lock:
            call_count += 1
            idx = call_count
        if idx == 1:
            entered_exec.set()
            assert release_exec.wait(timeout=10)
        return orig_run(**kwargs)

    monkeypatch.setattr(ref_task, "run_manifest_digest", _gated_run)

    def _run_celery() -> JobStatus:
        db = session_factory()
        try:
            return execute_reference_job_inline(db, job_id).status
        finally:
            db.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        fut_stale = pool.submit(_run_celery)
        try:
            assert entered_exec.wait(timeout=5)

            exp_db = session_factory()
            try:
                j = exp_db.get(EdaJob, job_id)
                assert j is not None
                j.lease_expires_at = utcnow() - timedelta(seconds=10)
                exp_db.commit()
                rec = recover_stale_jobs_and_workers(exp_db)
                exp_db.commit()
                assert rec["jobs_requeued"] == 1
            finally:
                exp_db.close()

            retry_status = pool.submit(_run_celery).result(timeout=10)
            assert retry_status == JobStatus.SUCCESS
            events_before = [(e.sequence_number, e.event_type) for e in _job_events(job_id)]
        finally:
            release_exec.set()
        stale_res = fut_stale.result(timeout=10)
        assert stale_res == JobStatus.SUCCESS

    assert call_count == 2
    assert _count_artifacts(job_id) == 1
    assert [(e.sequence_number, e.event_type) for e in _job_events(job_id)] == events_before


@pytest.mark.integration
def test_legitimate_retry_after_lease_expiry_succeeds(client: TestClient) -> None:
    job_id, [worker_a_id, worker_b_id] = _seed_project_and_job(
        client, target_worker_type="SELF_HOSTED", worker_count=2
    )
    session_factory = get_session_factory()

    # Worker A claims and crashes before completing.
    a_db = session_factory()
    try:
        worker_a = a_db.get(Worker, worker_a_id)
        assert worker_a is not None
        claimed_a = claim_next_job(a_db, worker_a)
        assert claimed_a is not None
        transition_job_status(a_db, claimed_a, target_status=JobStatus.RUNNING)
        claimed_a.lease_expires_at = utcnow() - timedelta(seconds=10)
        a_db.commit()
    finally:
        a_db.close()

    rec_db = session_factory()
    try:
        summary = recover_stale_jobs_and_workers(rec_db)
        rec_db.commit()
        assert summary["jobs_requeued"] == 1
    finally:
        rec_db.close()

    b_db = session_factory()
    try:
        worker_b = b_db.get(Worker, worker_b_id)
        assert worker_b is not None
        retried = execute_reference_job_inline(b_db, job_id, worker=worker_b)
        assert retried.status == JobStatus.SUCCESS
        assert retried.worker_id == worker_b_id
        assert retried.retry_count == 1
    finally:
        b_db.close()

    assert _count_artifacts(job_id) == 1
    ev_types = [e.event_type for e in _job_events(job_id)]
    assert JobEventType.WORKER_LOST in ev_types
    assert JobEventType.RETRY in ev_types
    assert ev_types.count(JobEventType.COMPLETED) == 1


@pytest.mark.postgres
def test_postgres_concurrent_claim_vs_inline_execution(tmp_path: Path) -> None:
    pg_url = os.environ.get("VLSI_TEST_POSTGRES_URL")
    if not pg_url:
        pytest.skip("VLSI_TEST_POSTGRES_URL is not set")

    engine = build_engine(pg_url)
    Base.metadata.create_all(bind=engine)
    session_factory = sessionmaker(
        bind=engine, autocommit=False, autoflush=False, expire_on_commit=False
    )
    set_storage_override(LocalStorageBackend(tmp_path / "pg_storage"))

    suffix = uuid.uuid4().hex[:8]
    db = session_factory()
    try:
        user = User(
            email=f"pg-race-{suffix}@vlsi.example.com",
            full_name="PG Race Tester",
            password_hash="not-used-in-service-test",
        )
        db.add(user)
        db.flush()
        org = Organization(name=f"PG Org {suffix}", slug=f"pg-org-{suffix}", created_by=user.id)
        db.add(org)
        db.flush()
        db.add(OrganizationMember(organization_id=org.id, user_id=user.id, role=Role.OWNER))
        project = Project(
            organization_id=org.id,
            name=f"PG Chip {suffix}",
            slug=f"pg-chip-{suffix}",
            created_by=user.id,
        )
        db.add(project)
        db.flush()
        revision = DesignRevision(
            project_id=project.id,
            revision_number=1,
            label="pg-r1",
            status=RevisionStatus.OPEN,
            created_by=user.id,
        )
        db.add(revision)
        db.flush()
        rtl = b"module pg_top; endmodule\n"
        storage_key = f"orgs/{org.id}/projects/{project.id}/revisions/{revision.id}/pg_top.sv"
        LocalStorageBackend(tmp_path / "pg_storage").put_bytes(storage_key, rtl, "text/plain")
        db.add(
            SourceFile(
                revision_id=revision.id,
                project_id=project.id,
                relative_path="rtl/pg_top.sv",
                size_bytes=len(rtl),
                sha256_hash="0" * 64,
                storage_bucket="local",
                storage_key=storage_key,
                uploaded_by=user.id,
            )
        )
        revision.status = RevisionStatus.SEALED
        revision.manifest_hash = "0" * 64
        revision.manifest_json = {"files": []}
        worker = Worker(
            organization_id=org.id,
            name=f"pg-worker-{suffix}",
            hostname="pg-node.local",
            worker_type=WorkerType.SELF_HOSTED,
            status=WorkerStatus.ONLINE,
            api_key_hash=uuid.uuid4().hex + uuid.uuid4().hex,
        )
        db.add(worker)
        db.flush()
        job, _ = submit_job(
            db,
            project=project,
            revision=revision,
            user_id=user.id,
            job_type=JobType.REFERENCE,
            target_worker_type=None,
        )
        db.commit()
        job_id = job.id
        worker_id = worker.id
    finally:
        db.close()

    barrier = threading.Barrier(2)

    def _celery_race() -> str:
        s = session_factory()
        try:
            barrier.wait(timeout=5)
            j = execute_reference_job_inline(s, job_id)
            return f"celery:{j.worker_id}"
        finally:
            s.close()

    def _worker_race() -> str | None:
        s = session_factory()
        try:
            w = s.get(Worker, worker_id)
            assert w is not None
            barrier.wait(timeout=5)
            claimed = claim_next_job(s, w)
            if claimed is None:
                return None
            transition_job_status(s, claimed, target_status=JobStatus.RUNNING, worker_id=w.id)
            store_job_artifact(
                s,
                job=claimed,
                name="reference-report.json",
                data=b'{"winner": "self_hosted"}',
                content_type="application/json",
                artifact_type="reference_report",
            )
            transition_job_status(s, claimed, target_status=JobStatus.SUCCESS, worker_id=w.id)
            s.commit()
            return f"worker:{w.id}"
        finally:
            s.close()

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            f_celery = pool.submit(_celery_race)
            f_worker = pool.submit(_worker_race)
            _ = f_celery.result(timeout=15)
            worker_outcome = f_worker.result(timeout=15)

        check_db = session_factory()
        try:
            final_job = check_db.get(EdaJob, job_id)
            assert final_job is not None
            assert final_job.status == JobStatus.SUCCESS
            if worker_outcome is not None:
                assert final_job.worker_id == worker_id
            else:
                assert final_job.worker_id is None
            artifacts = (
                check_db.execute(select(Artifact).where(Artifact.job_id == job_id)).scalars().all()
            )
            assert len(artifacts) == 1
            completed = (
                check_db.execute(
                    select(JobEvent).where(
                        JobEvent.job_id == job_id,
                        JobEvent.event_type == JobEventType.COMPLETED,
                    )
                )
                .scalars()
                .all()
            )
            assert len(completed) == 1
        finally:
            check_db.close()
    finally:
        set_storage_override(None)
        engine.dispose()


def _create_cloud_worker(db: Any, name: str = "cloud-node-1") -> uuid.UUID:
    worker = Worker(
        organization_id=None,
        name=name,
        hostname=f"{name}.internal",
        worker_type=WorkerType.CLOUD,
        status=WorkerStatus.ONLINE,
        api_key_hash=hash_token(f"wk_cloud_{uuid.uuid4().hex}"),
    )
    db.add(worker)
    db.commit()
    return worker.id


@pytest.mark.integration
def test_concurrent_cloud_and_self_hosted_worker_claims_unpinned_once(
    client: TestClient,
) -> None:
    job_id, [sh_worker_id] = _seed_project_and_job(client, target_worker_type=None)
    session_factory = get_session_factory()
    setup_db = session_factory()
    try:
        cloud_worker_id = _create_cloud_worker(setup_db, "cloud-race-1")
    finally:
        setup_db.close()

    barrier = threading.Barrier(2)

    def _claim(wid: uuid.UUID) -> tuple[uuid.UUID, uuid.UUID | None]:
        db = session_factory()
        try:
            worker = db.get(Worker, wid)
            assert worker is not None
            # Release SQLite DEFERRED read snapshot before the barrier.
            db.expunge(worker)
            db.rollback()
            barrier.wait(timeout=5)
            claimed = claim_next_job(db, worker)
            db.commit()
            return wid, (claimed.id if claimed is not None else None)
        finally:
            db.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(_claim, [cloud_worker_id, sh_worker_id]))

    winners = [(wid, jid) for wid, jid in outcomes if jid is not None]
    assert len(winners) == 1
    winner_id, claimed_job_id = winners[0]
    assert claimed_job_id == job_id
    assert [jid for _, jid in outcomes].count(None) == 1

    ev_types = [e.event_type for e in _job_events(job_id)]
    assert ev_types.count(JobEventType.CLAIMED) == 1

    verify_db = session_factory()
    try:
        job = verify_db.get(EdaJob, job_id)
        assert job is not None
        assert job.status == JobStatus.CLAIMED
        assert job.worker_id == winner_id
    finally:
        verify_db.close()


@pytest.mark.integration
def test_cloud_pinned_job_excluded_from_self_hosted_worker_and_claimed_by_cloud(
    client: TestClient,
) -> None:
    job_id, [sh_worker_id] = _seed_project_and_job(client, target_worker_type="CLOUD")
    session_factory = get_session_factory()
    setup_db = session_factory()
    try:
        cloud_worker_id = _create_cloud_worker(setup_db, "cloud-pinned-1")
    finally:
        setup_db.close()

    # Self-hosted worker polling first must not claim a CLOUD-pinned job.
    sh_db = session_factory()
    try:
        sh_worker = sh_db.get(Worker, sh_worker_id)
        assert sh_worker is not None
        assert claim_next_job(sh_db, sh_worker) is None
        sh_db.commit()
    finally:
        sh_db.close()

    assert _job_events(job_id)[0].event_type == JobEventType.QUEUED
    assert len(_job_events(job_id)) == 1

    # Cloud worker claims the job cleanly.
    cloud_db = session_factory()
    try:
        cloud_worker = cloud_db.get(Worker, cloud_worker_id)
        assert cloud_worker is not None
        claimed = claim_next_job(cloud_db, cloud_worker)
        assert claimed is not None
        assert claimed.id == job_id
        assert claimed.status == JobStatus.CLAIMED
        assert claimed.worker_id == cloud_worker_id
        cloud_db.commit()
    finally:
        cloud_db.close()

    # Subsequent poll by self-hosted worker still sees nothing.
    sh_db2 = session_factory()
    try:
        sh_worker2 = sh_db2.get(Worker, sh_worker_id)
        assert sh_worker2 is not None
        assert claim_next_job(sh_db2, sh_worker2) is None
    finally:
        sh_db2.close()


@pytest.mark.postgres
def test_postgres_concurrent_cloud_vs_self_hosted_claim() -> None:
    pg_url = os.environ.get("VLSI_TEST_POSTGRES_URL")
    if not pg_url:
        pytest.skip("VLSI_TEST_POSTGRES_URL is not set")

    engine = build_engine(pg_url)
    Base.metadata.create_all(bind=engine)
    session_factory = sessionmaker(
        bind=engine, autocommit=False, autoflush=False, expire_on_commit=False
    )

    suffix = uuid.uuid4().hex[:8]
    db = session_factory()
    try:
        user = User(
            email=f"pg-cloud-sh-{suffix}@vlsi.example.com",
            full_name="PG Cloud vs SH",
            password_hash="not-used-in-service-test",
        )
        db.add(user)
        db.flush()
        org = Organization(name=f"PG CSH {suffix}", slug=f"pg-csh-{suffix}", created_by=user.id)
        db.add(org)
        db.flush()
        db.add(OrganizationMember(organization_id=org.id, user_id=user.id, role=Role.OWNER))
        project = Project(
            organization_id=org.id,
            name=f"PG CSH Chip {suffix}",
            slug=f"pg-csh-chip-{suffix}",
            created_by=user.id,
        )
        db.add(project)
        db.flush()
        revision = DesignRevision(
            project_id=project.id,
            revision_number=1,
            label="pg-csh-r1",
            status=RevisionStatus.SEALED,
            manifest_hash="0" * 64,
            manifest_json={"files": []},
            created_by=user.id,
        )
        db.add(revision)
        db.flush()
        cloud_worker = Worker(
            organization_id=None,
            name=f"pg-cloud-{suffix}",
            hostname="pg-cloud.internal",
            worker_type=WorkerType.CLOUD,
            status=WorkerStatus.ONLINE,
            api_key_hash=hash_token(f"wk_pg_cloud_{suffix}"),
        )
        sh_worker = Worker(
            organization_id=org.id,
            name=f"pg-sh-{suffix}",
            hostname="pg-sh.local",
            worker_type=WorkerType.SELF_HOSTED,
            status=WorkerStatus.ONLINE,
            api_key_hash=hash_token(f"wk_pg_sh_{suffix}"),
        )
        db.add_all([cloud_worker, sh_worker])
        db.flush()
        job, _ = submit_job(
            db,
            project=project,
            revision=revision,
            user_id=user.id,
            job_type=JobType.REFERENCE,
            target_worker_type=None,
        )
        db.commit()
        job_id = job.id
        worker_ids = [cloud_worker.id, sh_worker.id]
    finally:
        db.close()

    barrier = threading.Barrier(2)

    def _claim(wid: uuid.UUID) -> tuple[uuid.UUID, uuid.UUID | None]:
        s = session_factory()
        try:
            w = s.get(Worker, wid)
            assert w is not None
            barrier.wait(timeout=5)
            claimed = claim_next_job(s, w)
            s.commit()
            return wid, (claimed.id if claimed is not None else None)
        finally:
            s.close()

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(_claim, worker_ids))

        winners = [(wid, jid) for wid, jid in outcomes if jid is not None]
        assert len(winners) == 1
        winner_id, claimed_job_id = winners[0]
        assert claimed_job_id == job_id
        assert [jid for _, jid in outcomes].count(None) == 1

        check_db = session_factory()
        try:
            final_job = check_db.get(EdaJob, job_id)
            assert final_job is not None
            assert final_job.status == JobStatus.CLAIMED
            assert final_job.worker_id == winner_id
            claimed_events = (
                check_db.execute(
                    select(JobEvent).where(
                        JobEvent.job_id == job_id,
                        JobEvent.event_type == JobEventType.CLAIMED,
                    )
                )
                .scalars()
                .all()
            )
            assert len(claimed_events) == 1
        finally:
            check_db.close()
    finally:
        engine.dispose()


@pytest.mark.integration
def test_offline_and_draining_workers_cannot_claim_jobs(client: TestClient) -> None:
    register_and_login(client, "status-gate@vlsi.example.com", "Gate Eng")
    org_id = client.get("/api/v1/organizations").json()["items"][0]["id"]
    proj = client.post(
        "/api/v1/projects",
        json={"organization_id": org_id, "name": "Gate Chip"},
        headers=CSRF_HEADERS,
    ).json()
    rev = client.post(
        f"/api/v1/projects/{proj['id']}/revisions",
        json={"label": "r1", "auto_seal": True},
        headers=CSRF_HEADERS,
    ).json()
    job_res = client.post(
        "/api/v1/jobs",
        json={
            "project_id": proj["id"],
            "revision_id": rev["id"],
            "job_type": "REFERENCE",
            "target_worker_type": "SELF_HOSTED",
        },
        headers=CSRF_HEADERS,
    )
    assert job_res.status_code == 201, job_res.text
    job_id = uuid.UUID(job_res.json()["id"])

    prov = client.post(
        "/api/v1/workers/provision",
        json={"organization_id": org_id, "name": "offline-node", "hostname": "off.local"},
        headers=CSRF_HEADERS,
    )
    assert prov.status_code == 201, prov.text
    token = prov.json()["worker_token"]

    # Newly provisioned OFFLINE worker cannot claim jobs before registering.
    pre_claim = client.post("/api/v1/workers/jobs/claim", headers={"X-Worker-Token": token})
    assert pre_claim.status_code == 204

    reg = client.post(
        "/api/v1/workers/register",
        json={"name": "offline-node", "hostname": "off.local"},
        headers={"X-Worker-Token": token},
    )
    assert reg.status_code == 200, reg.text

    # DRAINING worker via heartbeat cannot claim new jobs either.
    hb = client.post(
        "/api/v1/workers/heartbeat",
        json={"status": "DRAINING", "resources_json": {}},
        headers={"X-Worker-Token": token},
    )
    assert hb.status_code == 200, hb.text
    drain_claim = client.post("/api/v1/workers/jobs/claim", headers={"X-Worker-Token": token})
    assert drain_claim.status_code == 204

    db = get_session_factory()()
    try:
        job = db.get(EdaJob, job_id)
        assert job is not None
        assert job.status == JobStatus.QUEUED
        assert job.worker_id is None
    finally:
        db.close()
