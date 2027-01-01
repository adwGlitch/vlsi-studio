"""Regression tests for automatic stale-job recovery, beat scheduling, locks, and health."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import redis
from apps.api.tests.conftest import CSRF_HEADERS, register_and_login
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.config import get_settings
from app.database import get_session_factory, utcnow
from app.errors import AppError
from app.models import (
    AuditLog,
    AuditStatus,
    EdaJob,
    JobEvent,
    JobEventType,
    JobStatus,
    Worker,
    WorkerStatus,
    WorkerType,
)
from app.security.passwords import hash_token
from app.services import celery_app as celery_module
from app.services.job_service import recover_stale_jobs_and_workers
from app.services.storage import LocalStorageBackend
from app.services.storage_cleanup import CLEANUP_COMPLETED_ACTION, CLEANUP_PENDING_ACTION


class FakeRedis:
    """In-memory stand-in for redis.Redis covering NX locks, TTL tracking, and Lua release."""

    def __init__(self) -> None:
        self.store: dict[str, str] = {}
        self.ttls: dict[str, int | None] = {}
        self.eval_calls: list[tuple[str, int, tuple[str, ...]]] = []
        self.closed = False

    def set(
        self,
        key: str,
        value: str,
        *,
        nx: bool = False,
        ex: int | None = None,
    ) -> bool:
        if nx and key in self.store:
            return False
        self.store[key] = value
        self.ttls[key] = ex
        return True

    def get(self, key: str) -> bytes | None:
        val = self.store.get(key)
        return val.encode("utf-8") if val is not None else None

    def eval(self, script: str, numkeys: int, *keys_and_args: str) -> int:
        self.eval_calls.append((script, numkeys, keys_and_args))
        if numkeys == 1 and len(keys_and_args) == 2:
            key, token = keys_and_args
            if self.store.get(key) == token:
                del self.store[key]
                self.ttls.pop(key, None)
                return 1
            return 0
        if numkeys == 2 and len(keys_and_args) == 5:
            lock_key, hb_key, token, hb_val, ttl_str = keys_and_args
            if self.store.get(lock_key) == token:
                self.store[hb_key] = hb_val
                self.ttls[hb_key] = int(ttl_str)
                return 1
            return 0
        raise ValueError("Unexpected Lua eval arguments")

    def close(self) -> None:
        self.closed = True


def _seed_job(
    client: TestClient,
    *,
    email: str = "autorec@vlsi.example.com",
    register: bool = True,
    target_worker_type: str | None = None,
    status: JobStatus = JobStatus.RUNNING,
    lease_offset_seconds: int = -15,
    started_offset_seconds: int = -30,
    claimed_offset_seconds: int = -35,
    retry_count: int = 0,
    max_retries: int = 2,
    timeout_seconds: int = 300,
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    if register:
        register_and_login(client, email, "Recovery Eng")
    org_id_str = client.get("/api/v1/organizations").json()["items"][0]["id"]
    proj = client.post(
        "/api/v1/projects",
        json={"organization_id": org_id_str, "name": f"Rec Proj {uuid.uuid4().hex[:6]}"},
        headers=CSRF_HEADERS,
    ).json()
    rev = client.post(
        f"/api/v1/projects/{proj['id']}/revisions",
        json={"label": f"r-{uuid.uuid4().hex[:6]}", "auto_seal": True},
        headers=CSRF_HEADERS,
    ).json()
    payload: dict[str, Any] = {
        "project_id": proj["id"],
        "revision_id": rev["id"],
        "job_type": "REFERENCE",
        "timeout_seconds": timeout_seconds,
    }
    if target_worker_type is not None:
        payload["target_worker_type"] = target_worker_type
    job_res = client.post("/api/v1/jobs", json=payload, headers=CSRF_HEADERS)
    assert job_res.status_code == 201, job_res.text
    job_id = uuid.UUID(job_res.json()["id"])

    db = get_session_factory()()
    try:
        job = db.get(EdaJob, job_id)
        assert job is not None
        now = utcnow()
        job.status = status
        job.worker_id = None
        job.claimed_at = now + timedelta(seconds=claimed_offset_seconds)
        job.started_at = (
            now + timedelta(seconds=started_offset_seconds) if status == JobStatus.RUNNING else None
        )
        job.lease_expires_at = now + timedelta(seconds=lease_offset_seconds)
        job.retry_count = retry_count
        job.max_retries = max_retries
        job.timeout_seconds = timeout_seconds
        db.commit()
    finally:
        db.close()

    return uuid.UUID(org_id_str), uuid.UUID(proj["id"]), job_id


def _seed_stale_worker(org_id: uuid.UUID | None, name: str) -> uuid.UUID:
    db = get_session_factory()()
    try:
        worker = Worker(
            organization_id=org_id,
            name=name,
            hostname=f"{name}.local",
            worker_type=WorkerType.CLOUD if org_id is None else WorkerType.SELF_HOSTED,
            status=WorkerStatus.ONLINE,
            api_key_hash=hash_token(f"wk_{uuid.uuid4().hex}"),
            last_heartbeat_at=utcnow() - timedelta(seconds=600),
        )
        db.add(worker)
        db.commit()
        return worker.id
    finally:
        db.close()


def _enable_fake_redis(monkeypatch: pytest.MonkeyPatch, fake: FakeRedis) -> None:
    monkeypatch.setenv("VLSI_EVENT_BUS_BACKEND", "redis")
    get_settings.cache_clear()
    monkeypatch.setattr(redis.Redis, "from_url", classmethod(lambda cls, *args, **kw: fake))


@pytest.mark.integration
def test_beat_schedule_registers_recovery_task() -> None:
    entry = celery_module.celery_app.conf.beat_schedule["recover-stale-jobs-and-workers"]
    expected_interval = get_settings().recovery_interval_seconds
    assert entry["task"] == "vlsi.jobs.recover_stale"
    assert entry["schedule"] == float(expected_interval)
    assert entry["options"]["expires"] == max(expected_interval - 1, 5)


@pytest.mark.integration
def test_stale_claimed_job_recovered_and_reenqueued(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, job_id = _seed_job(client, status=JobStatus.CLAIMED, target_worker_type=None)
    requeued: list[uuid.UUID] = []
    monkeypatch.setattr(celery_module, "enqueue_reference_job", requeued.append)

    summary = celery_module.recover_stale_task()
    assert summary["jobs_requeued"] == 1
    assert summary["jobs_failed"] == 0
    assert summary["jobs_timed_out"] == 0
    assert requeued == [job_id]

    db = get_session_factory()()
    try:
        job = db.get(EdaJob, job_id)
        assert job is not None
        assert job.status == JobStatus.QUEUED
        assert job.worker_id is None
        assert job.retry_count == 1
        assert job.lease_expires_at is None
    finally:
        db.close()


@pytest.mark.integration
@pytest.mark.parametrize(
    ("target_worker_type", "expect_enqueue"),
    [
        (None, True),
        ("", True),
        ("CLOUD", True),
        ("SELF_HOSTED", False),
        ("cloud", False),
        (" CLOUD ", False),
        ("   ", False),
    ],
)
def test_stale_running_job_reenqueue_respects_worker_type(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    target_worker_type: str | None,
    expect_enqueue: bool,
) -> None:
    api_target = (
        target_worker_type if target_worker_type in (None, "CLOUD", "SELF_HOSTED") else None
    )
    _, _, job_id = _seed_job(client, status=JobStatus.RUNNING, target_worker_type=api_target)
    if target_worker_type not in (None, "CLOUD", "SELF_HOSTED"):
        db = get_session_factory()()
        try:
            job = db.get(EdaJob, job_id)
            assert job is not None
            job.payload_json = {**job.payload_json, "target_worker_type": target_worker_type}
            db.commit()
        finally:
            db.close()

    enqueued: list[uuid.UUID] = []
    monkeypatch.setattr(celery_module, "enqueue_reference_job", enqueued.append)

    summary = celery_module.recover_stale_task()
    assert summary["jobs_requeued"] == 1
    assert enqueued == ([job_id] if expect_enqueue else [])

    db = get_session_factory()()
    try:
        job = db.get(EdaJob, job_id)
        assert job is not None
        assert job.status == JobStatus.QUEUED
        assert job.retry_count == 1
    finally:
        db.close()


@pytest.mark.integration
def test_healthy_long_running_job_not_recovered(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, job_id = _seed_job(
        client,
        status=JobStatus.RUNNING,
        lease_offset_seconds=120,
        started_offset_seconds=-100,
        timeout_seconds=600,
    )
    enqueued: list[uuid.UUID] = []
    monkeypatch.setattr(celery_module, "enqueue_reference_job", enqueued.append)

    summary = celery_module.recover_stale_task()
    assert summary == {
        "workers_marked_offline": 0,
        "jobs_requeued": 0,
        "jobs_timed_out": 0,
        "jobs_failed": 0,
    }
    assert enqueued == []

    db = get_session_factory()()
    try:
        job = db.get(EdaJob, job_id)
        assert job is not None
        assert job.status == JobStatus.RUNNING
        assert job.retry_count == 0
    finally:
        db.close()


@pytest.mark.integration
def test_retry_exhaustion_marks_failed_worker_lost_without_reenqueue(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, job_id = _seed_job(
        client,
        status=JobStatus.RUNNING,
        retry_count=2,
        max_retries=2,
        target_worker_type=None,
    )
    enqueued: list[uuid.UUID] = []
    monkeypatch.setattr(celery_module, "enqueue_reference_job", enqueued.append)

    summary = celery_module.recover_stale_task()
    assert summary["jobs_failed"] == 1
    assert summary["jobs_requeued"] == 0
    assert enqueued == []

    db = get_session_factory()()
    try:
        job = db.get(EdaJob, job_id)
        assert job is not None
        assert job.status == JobStatus.FAILED
        assert job.error_code == "WORKER_LOST"
    finally:
        db.close()


@pytest.mark.integration
def test_execution_timeout_transitions_to_timeout(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, job_id = _seed_job(
        client,
        status=JobStatus.RUNNING,
        started_offset_seconds=-120,
        claimed_offset_seconds=-125,
        lease_offset_seconds=60,
        timeout_seconds=30,
    )
    enqueued: list[uuid.UUID] = []
    monkeypatch.setattr(celery_module, "enqueue_reference_job", enqueued.append)

    summary = celery_module.recover_stale_task()
    assert summary["jobs_timed_out"] == 1
    assert summary["jobs_requeued"] == 0
    assert enqueued == []

    db = get_session_factory()()
    try:
        job = db.get(EdaJob, job_id)
        assert job is not None
        assert job.status == JobStatus.TIMEOUT
        assert job.error_code == "EXECUTION_TIMEOUT"
        events = db.execute(select(JobEvent).where(JobEvent.job_id == job_id)).scalars().all()
        assert any(e.event_type == JobEventType.TIMEOUT for e in events)
    finally:
        db.close()


@pytest.mark.integration
def test_global_recovery_marks_dead_workers_offline_across_orgs(client: TestClient) -> None:
    org_a, _, _ = _seed_job(
        client,
        email="org-a-rec@vlsi.example.com",
        status=JobStatus.RUNNING,
        lease_offset_seconds=120,
    )
    client.post("/api/v1/auth/logout", headers=CSRF_HEADERS)
    org_b, _, _ = _seed_job(
        client,
        email="org-b-rec@vlsi.example.com",
        status=JobStatus.RUNNING,
        lease_offset_seconds=120,
    )
    worker_a = _seed_stale_worker(org_a, "dead-org-a")
    worker_b = _seed_stale_worker(org_b, "dead-org-b")
    worker_global = _seed_stale_worker(None, "dead-global")

    summary = celery_module.recover_stale_task()
    assert summary["workers_marked_offline"] == 3

    db = get_session_factory()()
    try:
        for wid in (worker_a, worker_b, worker_global):
            worker = db.get(Worker, wid)
            assert worker is not None
            assert worker.status == WorkerStatus.OFFLINE
    finally:
        db.close()

    # Optional output parameter remains compatible with direct calls.
    requeued_list: list[uuid.UUID] = []
    db = get_session_factory()()
    try:
        empty = recover_stale_jobs_and_workers(
            db, organization_ids=[org_a], requeued_job_ids=requeued_list
        )
        assert empty["jobs_requeued"] == 0
        assert requeued_list == []
    finally:
        db.close()


@pytest.mark.integration
def test_redis_lock_skips_overlap_and_lua_release_checks_owner(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, job_id = _seed_job(client, status=JobStatus.RUNNING, target_worker_type=None)
    fake = FakeRedis()
    _enable_fake_redis(monkeypatch, fake)

    enqueued: list[uuid.UUID] = []
    monkeypatch.setattr(celery_module, "enqueue_reference_job", enqueued.append)

    try:
        # Lock already held by another runner -> skip cleanly with zero DB mutation.
        assert fake.set(celery_module.RECOVERY_LOCK_KEY, "other-owner-token", nx=True, ex=25)

        skipped = celery_module.recover_stale_task()
        assert skipped == {
            "skipped": 1,
            "workers_marked_offline": 0,
            "jobs_requeued": 0,
            "jobs_timed_out": 0,
            "jobs_failed": 0,
        }
        assert fake.closed is True
        fake.closed = False
        assert enqueued == []
        assert fake.store[celery_module.RECOVERY_LOCK_KEY] == "other-owner-token"

        db = get_session_factory()()
        try:
            job = db.get(EdaJob, job_id)
            assert job is not None
            assert job.status == JobStatus.RUNNING
            assert job.retry_count == 0
        finally:
            db.close()

        # Owner-checked Lua release must refuse wrong token and succeed for matching token.
        assert (
            celery_module._release_recovery_lock(
                fake, celery_module.RECOVERY_LOCK_KEY, "wrong-token"
            )
            is False
        )
        assert fake.store[celery_module.RECOVERY_LOCK_KEY] == "other-owner-token"
        assert 'redis.call("get", KEYS[1]) == ARGV[1]' in fake.eval_calls[0][0]
        assert 'redis.call("del", KEYS[1])' in fake.eval_calls[0][0]
        assert (
            celery_module._release_recovery_lock(
                fake, celery_module.RECOVERY_LOCK_KEY, "other-owner-token"
            )
            is True
        )
        assert celery_module.RECOVERY_LOCK_KEY not in fake.store

        # Now lock is free -> tick runs, releases lock via Lua, and writes heartbeat.
        ran = celery_module.recover_stale_task()
        assert ran["jobs_requeued"] == 1
        assert enqueued == [job_id]
        assert celery_module.RECOVERY_LOCK_KEY not in fake.store
        raw_hb = fake.get(celery_module.RECOVERY_LAST_RUN_KEY)
        assert raw_hb is not None
        hb = json.loads(raw_hb.decode("utf-8"))
        assert hb["skipped"] == 0
        assert hb["summary"]["jobs_requeued"] == 1
        assert hb["storage_cleanup"] == {"scheduled": 1}
        assert fake.ttls[celery_module.RECOVERY_LAST_RUN_KEY] == max(
            get_settings().recovery_interval_seconds * 6, 86400
        )

        # Redis failure during lock acquisition skips safely instead of crashing.
        def _boom(*args: Any, **kwargs: Any) -> Any:
            raise redis.ConnectionError("redis down")

        monkeypatch.setattr(redis.Redis, "from_url", classmethod(_boom))
        err_skipped = celery_module.recover_stale_task()
        assert err_skipped["skipped"] == 1
    finally:
        get_settings.cache_clear()


@pytest.mark.integration
def test_recover_stale_task_replays_pending_storage_cleanup(
    isolated_env: dict[str, object],
) -> None:
    from app.models import Organization, User

    storage = isolated_env["storage"]
    assert isinstance(storage, LocalStorageBackend)
    project_id = uuid.uuid4()
    cleanup_id = f"cleanup-{uuid.uuid4().hex}"

    db = get_session_factory()()
    try:
        user = User(
            email=f"cleanup-{uuid.uuid4().hex[:8]}@vlsi.example.com",
            full_name="Cleanup Owner",
            password_hash="not-used",
        )
        db.add(user)
        db.flush()
        org = Organization(
            name="Cleanup Org",
            slug=f"cleanup-{uuid.uuid4().hex[:8]}",
            created_by=user.id,
        )
        db.add(org)
        db.flush()
        key = f"orgs/{org.id}/projects/{project_id}/revisions/{uuid.uuid4()}/files/{uuid.uuid4()}"
        storage.put_bytes(key, b"module orphaned; endmodule\n", "text/plain")
        db.add(
            AuditLog(
                action=CLEANUP_PENDING_ACTION,
                resource_type="project",
                resource_id=str(project_id),
                organization_id=org.id,
                actor_user_id=user.id,
                status=AuditStatus.SUCCESS,
                details_json={"cleanup_id": cleanup_id, "pending_keys": [key]},
            )
        )
        db.commit()
    finally:
        db.close()

    celery_module.recover_stale_task()

    with pytest.raises(AppError) as exc_info:
        storage.get_bytes(key)
    assert exc_info.value.status_code == 404

    db = get_session_factory()()
    try:
        completed = (
            db.execute(select(AuditLog).where(AuditLog.action == CLEANUP_COMPLETED_ACTION))
            .scalars()
            .all()
        )
        assert len(completed) == 1
        assert completed[0].details_json["cleanup_id"] == cleanup_id
        assert completed[0].details_json["deleted_count"] == 1
    finally:
        db.close()


@pytest.mark.integration
def test_recovery_health_and_metrics_modes(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Default pytest env uses memory event bus.
    mem_res = client.get("/api/v1/health/recovery")
    assert mem_res.status_code == 200
    mem = mem_res.json()
    assert mem["status"] == "local_eager_mode"
    assert mem["scheduler"] == "memory"
    assert mem["last_run_at"] is None
    assert mem["age_seconds"] is None

    fake = FakeRedis()
    _enable_fake_redis(monkeypatch, fake)
    try:
        # Missing heartbeat -> unknown
        unk = client.get("/api/v1/health/recovery").json()
        assert unk["status"] == "unknown"
        assert unk["scheduler"] == "celery_beat"

        # Recent heartbeat -> ok + Prometheus gauge emitted
        now_ts = datetime.now(UTC)
        hb_ok = {
            "timestamp": now_ts.isoformat(),
            "skipped": 0,
            "summary": {
                "workers_marked_offline": 0,
                "jobs_requeued": 1,
                "jobs_timed_out": 0,
                "jobs_failed": 0,
            },
            "storage_cleanup": {
                "cleanups_attempted": 1,
                "cleanups_completed": 1,
                "objects_deleted": 2,
                "objects_failed": 0,
            },
        }
        fake.set(celery_module.RECOVERY_LAST_RUN_KEY, json.dumps(hb_ok))
        ok_data = client.get("/api/v1/health/recovery").json()
        assert ok_data["status"] == "ok"
        assert ok_data["scheduler"] == "celery_beat"
        assert ok_data["last_summary"]["jobs_requeued"] == 1
        assert ok_data["last_storage_cleanup"]["objects_deleted"] == 2
        assert ok_data["age_seconds"] is not None and ok_data["age_seconds"] >= 0

        metrics_res = client.get("/api/v1/metrics")
        assert metrics_res.status_code == 200
        assert "vlsi_recovery_last_run_timestamp_seconds" in metrics_res.text

        # Old heartbeat -> stale
        stale_ts = now_ts - timedelta(
            seconds=max(get_settings().recovery_interval_seconds * 4, 180)
        )
        fake.set(
            celery_module.RECOVERY_LAST_RUN_KEY,
            json.dumps({**hb_ok, "timestamp": stale_ts.isoformat()}),
        )
        stale_data = client.get("/api/v1/health/recovery").json()
        assert stale_data["status"] == "stale"
        assert stale_data["age_seconds"] is not None and stale_data["age_seconds"] > 90

        # Redis unreachable -> unavailable, no exception/secret leaked
        def _fail(*args: Any, **kwargs: Any) -> Any:
            raise redis.ConnectionError("secret://redis:password@host")

        monkeypatch.setattr(redis.Redis, "from_url", classmethod(_fail))
        unavail = client.get("/api/v1/health/recovery")
        assert unavail.status_code == 200
        assert unavail.json()["status"] == "unavailable"
        assert "secret" not in unavail.text
        assert "password" not in unavail.text
    finally:
        get_settings.cache_clear()


@pytest.mark.integration
def test_worker_heartbeat_and_event_renew_job_lease(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    org_id, _, job_id = _seed_job(
        client,
        status=JobStatus.QUEUED,
        target_worker_type="SELF_HOSTED",
        timeout_seconds=600,
    )
    db = get_session_factory()()
    try:
        job = db.get(EdaJob, job_id)
        assert job is not None
        job.claimed_at = None
        job.started_at = None
        job.lease_expires_at = None
        db.commit()
    finally:
        db.close()

    prov = client.post(
        "/api/v1/workers/provision",
        json={"organization_id": str(org_id), "name": "lease-node", "hostname": "lease.local"},
        headers=CSRF_HEADERS,
    )
    assert prov.status_code == 201, prov.text
    worker_headers = {"X-Worker-Token": prov.json()["worker_token"]}

    reg = client.post(
        "/api/v1/workers/register",
        json={
            "name": "lease-node",
            "hostname": "lease.local",
            "capabilities_json": {},
            "resources_json": {"cpu": 2},
        },
        headers=worker_headers,
    )
    assert reg.status_code == 200, reg.text

    claim = client.post("/api/v1/workers/jobs/claim", headers=worker_headers)
    assert claim.status_code == 200, claim.text
    assert claim.json()["job"]["id"] == str(job_id)
    fenced_headers = {
        **worker_headers,
        "X-Job-Fencing-Token": claim.json()["fencing_token"],
    }

    start = client.post(
        f"/api/v1/workers/jobs/{job_id}/status",
        json={"status": "RUNNING"},
        headers=fenced_headers,
    )
    assert start.status_code == 200, start.text

    lease_seconds = get_settings().job_lease_seconds

    def _backdate_lease(seconds_from_now: int) -> None:
        s = get_session_factory()()
        try:
            j = s.get(EdaJob, job_id)
            assert j is not None
            j.lease_expires_at = utcnow() + timedelta(seconds=seconds_from_now)
            s.commit()
        finally:
            s.close()

    def _read_lease() -> datetime:
        s = get_session_factory()()
        try:
            j = s.get(EdaJob, job_id)
            assert j is not None and j.lease_expires_at is not None
            return j.lease_expires_at
        finally:
            s.close()

    # Heartbeat renews lease_expires_at for active jobs owned by the worker.
    _backdate_lease(5)
    hb = client.post(
        "/api/v1/workers/heartbeat",
        json={"status": "BUSY", "resources_json": {"cpu": 2}},
        headers=worker_headers,
    )
    assert hb.status_code == 200, hb.text
    hb_lease = _read_lease()
    hb_aware = hb_lease if hb_lease.tzinfo else hb_lease.replace(tzinfo=UTC)
    assert (hb_aware - datetime.now(UTC)).total_seconds() > lease_seconds - 15

    # Posting a job log/event also renews lease_expires_at.
    _backdate_lease(5)
    ev = client.post(
        f"/api/v1/workers/jobs/{job_id}/events",
        json={"event_type": "LOG", "level": "INFO", "message": "still computing"},
        headers=fenced_headers,
    )
    assert ev.status_code == 201, ev.text
    ev_lease = _read_lease()
    ev_aware = ev_lease if ev_lease.tzinfo else ev_lease.replace(tzinfo=UTC)
    assert (ev_aware - datetime.now(UTC)).total_seconds() > lease_seconds - 15

    # Recovery must leave the renewed healthy long-running job untouched.
    enqueued: list[uuid.UUID] = []
    monkeypatch.setattr(celery_module, "enqueue_reference_job", enqueued.append)
    summary = celery_module.recover_stale_task()
    assert summary["jobs_requeued"] == 0
    assert summary["jobs_timed_out"] == 0
    assert enqueued == []

    check_db = get_session_factory()()
    try:
        final_job = check_db.get(EdaJob, job_id)
        assert final_job is not None
        assert final_job.status == JobStatus.RUNNING
        assert final_job.retry_count == 0
    finally:
        check_db.close()


@pytest.mark.integration
def test_storage_cleanup_lock_overlap_and_midrun_lock_loss(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, job_id = _seed_job(client, status=JobStatus.RUNNING, target_worker_type="CLOUD")
    fake = FakeRedis()
    _enable_fake_redis(monkeypatch, fake)

    enqueued: list[uuid.UUID] = []
    cleanup_calls = 0

    def _fail_if_cleanup_called(_db: Any) -> dict[str, int]:
        nonlocal cleanup_calls
        cleanup_calls += 1
        raise AssertionError("Cleanup replay must be skipped while STORAGE_CLEANUP_LOCK_KEY held")

    monkeypatch.setattr(celery_module, "enqueue_reference_job", enqueued.append)
    monkeypatch.setattr(celery_module, "replay_pending_storage_cleanups", _fail_if_cleanup_called)

    try:
        # Part A: STORAGE_CLEANUP_LOCK_KEY held -> Tx 1 still recovers job, Tx 2 skipped.
        assert fake.set(
            celery_module.STORAGE_CLEANUP_LOCK_KEY, "other-cleanup-owner", nx=True, ex=120
        )
        summary = celery_module.recover_stale_task()
        assert summary["jobs_requeued"] == 1
        assert enqueued == [job_id]
        assert cleanup_calls == 0
        assert fake.store[celery_module.STORAGE_CLEANUP_LOCK_KEY] == "other-cleanup-owner"
        assert (
            celery_module._release_recovery_lock(
                fake, celery_module.STORAGE_CLEANUP_LOCK_KEY, "wrong-cleanup-token"
            )
            is False
        )
        assert fake.store[celery_module.STORAGE_CLEANUP_LOCK_KEY] == "other-cleanup-owner"

        # Part B: RECOVERY_LOCK_KEY is already released BEFORE cleanup replay runs,
        # while STORAGE_CLEANUP_LOCK_KEY remains held until cleanup finishes.
        fake.store.pop(celery_module.RECOVERY_LAST_RUN_KEY, None)
        assert (
            celery_module._release_recovery_lock(
                fake, celery_module.STORAGE_CLEANUP_LOCK_KEY, "other-cleanup-owner"
            )
            is True
        )

        observed_locks_during_cleanup: list[tuple[bool, bool]] = []

        def _inspect_locks_during_cleanup(_db: Any) -> dict[str, int]:
            observed_locks_during_cleanup.append(
                (
                    celery_module.RECOVERY_LOCK_KEY in fake.store,
                    celery_module.STORAGE_CLEANUP_LOCK_KEY in fake.store,
                )
            )
            return {
                "cleanups_attempted": 0,
                "cleanups_completed": 0,
                "objects_deleted": 0,
                "objects_failed": 0,
            }

        monkeypatch.setattr(
            celery_module, "replay_pending_storage_cleanups", _inspect_locks_during_cleanup
        )
        celery_module.recover_stale_task()
        assert observed_locks_during_cleanup == [(False, True)]
        assert celery_module.STORAGE_CLEANUP_LOCK_KEY not in fake.store

        # Part C: RECOVERY_LOCK_KEY stolen mid-Tx1 -> atomic Lua heartbeat must skip write.
        fake.store.pop(celery_module.RECOVERY_LAST_RUN_KEY, None)
        orig_recover = celery_module.recover_stale_jobs_and_workers

        def _steal_lock_during_tx1(*args: Any, **kwargs: Any) -> dict[str, int]:
            out = orig_recover(*args, **kwargs)
            fake.store[celery_module.RECOVERY_LOCK_KEY] = "hijacker-owner-token"
            return out

        monkeypatch.setattr(celery_module, "recover_stale_jobs_and_workers", _steal_lock_during_tx1)
        celery_module.recover_stale_task()
        assert celery_module.RECOVERY_LAST_RUN_KEY not in fake.store
        assert fake.store[celery_module.RECOVERY_LOCK_KEY] == "hijacker-owner-token"
    finally:
        get_settings.cache_clear()
