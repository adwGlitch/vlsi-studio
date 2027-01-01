"""Integration tests for worker-type dispatch routing, enqueue failures, and Celery dedup."""

from __future__ import annotations

import hashlib
import logging
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from typing import Any

import pytest
import redis
from apps.api.tests.conftest import CSRF_HEADERS, register_and_login
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.config import get_settings
from app.database import get_session_factory, utcnow
from app.models import Artifact, EdaJob, JobEvent, JobEventType, JobStatus
from app.services import celery_app as celery_module
from reference_worker import task as ref_task


class _FakeRedis:
    """Minimal in-memory Redis stand-in for NX locks, cooldowns, and Lua release."""

    def __init__(self) -> None:
        self.store: dict[str, str] = {}
        self.ttls: dict[str, int | None] = {}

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

    def delete(self, key: str) -> int:
        if key in self.store:
            del self.store[key]
            self.ttls.pop(key, None)
            return 1
        return 0

    def eval(self, _script: str, numkeys: int, *keys_and_args: str) -> int:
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
        return None


def _create_sealed_project_revision(
    client: TestClient, email: str = "dispatch@vlsi.example.com"
) -> tuple[str, str, str]:
    register_and_login(client, email, "Dispatch Engineer")
    org_id = client.get("/api/v1/organizations").json()["items"][0]["id"]
    proj = client.post(
        "/api/v1/projects",
        json={"organization_id": org_id, "name": f"Dispatch Chip {uuid.uuid4().hex[:6]}"},
        headers=CSRF_HEADERS,
    )
    assert proj.status_code == 201, proj.text
    project_id = proj.json()["id"]

    rev = client.post(
        f"/api/v1/projects/{project_id}/revisions",
        json={"label": f"r-{uuid.uuid4().hex[:6]}"},
        headers=CSRF_HEADERS,
    )
    assert rev.status_code == 201, rev.text
    revision_id = rev.json()["id"]

    rtl = b"module top(input logic clk, output logic q);\n  assign q = clk;\nendmodule\n"
    up = client.post(
        f"/api/v1/revisions/{revision_id}/files",
        files={"file": ("top.sv", rtl, "text/plain")},
        data={"relative_path": "rtl/top.sv"},
        headers=CSRF_HEADERS,
    )
    assert up.status_code == 201, up.text

    seal = client.post(f"/api/v1/revisions/{revision_id}/seal", headers=CSRF_HEADERS)
    assert seal.status_code == 200, seal.text
    return org_id, project_id, revision_id


def _submit_job_payload(
    project_id: str,
    revision_id: str,
    target_worker_type: str | None,
    **extra: Any,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "project_id": project_id,
        "revision_id": revision_id,
        "job_type": "REFERENCE",
        "config_json": {"task_name": "manifest_digest"},
        **extra,
    }
    if target_worker_type != "__OMIT__":
        payload["target_worker_type"] = target_worker_type
    return payload


def _assert_job_events_and_artifact(client: TestClient, job_id: str) -> None:
    events_res = client.get(f"/api/v1/jobs/{job_id}/events")
    assert events_res.status_code == 200, events_res.text
    ev_types = [e["event_type"] for e in events_res.json()]
    assert ev_types.count(JobEventType.QUEUED.value) == 1
    assert ev_types.count(JobEventType.CLAIMED.value) == 1
    assert ev_types.count(JobEventType.STARTED.value) == 1
    assert ev_types.count(JobEventType.COMPLETED.value) == 1

    arts_res = client.get(f"/api/v1/jobs/{job_id}/artifacts")
    assert arts_res.status_code == 200, arts_res.text
    arts = arts_res.json()
    assert len(arts) == 1
    art = arts[0]
    assert art["artifact_type"] == "reference_report"
    assert art["name"] == "reference-report.json"

    dl = client.get(f"/api/v1/artifacts/{art['id']}/download")
    assert dl.status_code == 200, dl.text
    digest = hashlib.sha256(dl.content).hexdigest()
    assert digest == art["sha256_hash"]
    assert dl.headers["X-Content-SHA256"] == art["sha256_hash"]
    report = dl.json()
    assert report["task"] == "manifest_digest"
    assert report["file_count"] == 1
    assert report["files"][0]["integrity_verified"] is True


@pytest.mark.integration
@pytest.mark.parametrize(
    ("target_worker_type", "expected_persisted", "expect_enqueue"),
    [
        ("CLOUD", "CLOUD", True),
        (None, None, True),
        ("__OMIT__", None, True),
        ("SELF_HOSTED", "SELF_HOSTED", False),
    ],
)
def test_submit_job_dispatch_routing_redis_mode(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    target_worker_type: str | None,
    expected_persisted: str | None,
    expect_enqueue: bool,
) -> None:
    _, project_id, revision_id = _create_sealed_project_revision(client)
    enqueued: list[uuid.UUID] = []
    monkeypatch.setenv("VLSI_EVENT_BUS_BACKEND", "redis")
    monkeypatch.setenv("VLSI_CELERY_TASK_ALWAYS_EAGER", "false")
    get_settings.cache_clear()
    monkeypatch.setattr("app.routes.jobs.enqueue_reference_job", enqueued.append)

    try:
        res = client.post(
            "/api/v1/jobs",
            json=_submit_job_payload(project_id, revision_id, target_worker_type),
            headers=CSRF_HEADERS,
        )
        assert res.status_code == 201, res.text
        data = res.json()
        job_id = uuid.UUID(data["id"])
        assert data["status"] == JobStatus.QUEUED.value
        assert enqueued == ([job_id] if expect_enqueue else [])

        db = get_session_factory()()
        try:
            job = db.get(EdaJob, job_id)
            assert job is not None
            assert job.payload_json["target_worker_type"] == expected_persisted
        finally:
            db.close()
    finally:
        get_settings.cache_clear()


@pytest.mark.integration
@pytest.mark.parametrize(
    ("target_worker_type", "expect_inline"),
    [
        ("CLOUD", True),
        (None, True),
        ("__OMIT__", True),
        ("SELF_HOSTED", False),
    ],
)
def test_submit_job_dispatch_routing_eager_mode(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    target_worker_type: str | None,
    expect_inline: bool,
) -> None:
    _, project_id, revision_id = _create_sealed_project_revision(client)
    monkeypatch.setenv("VLSI_EVENT_BUS_BACKEND", "memory")
    monkeypatch.setenv("VLSI_CELERY_TASK_ALWAYS_EAGER", "true")
    get_settings.cache_clear()

    def _fail_enqueue(_job_id: uuid.UUID) -> None:
        raise AssertionError("enqueue_reference_job must not be called in eager mode")

    monkeypatch.setattr("app.routes.jobs.enqueue_reference_job", _fail_enqueue)
    try:
        res = client.post(
            "/api/v1/jobs",
            json=_submit_job_payload(project_id, revision_id, target_worker_type),
            headers=CSRF_HEADERS,
        )
        assert res.status_code == 201, res.text
        data = res.json()
        job_id = data["id"]

        if expect_inline:
            assert data["status"] == JobStatus.SUCCESS.value
            _assert_job_events_and_artifact(client, job_id)
        else:
            assert data["status"] == JobStatus.QUEUED.value
            assert client.get(f"/api/v1/jobs/{job_id}/artifacts").json() == []
            events = client.get(f"/api/v1/jobs/{job_id}/events").json()
            assert [e["event_type"] for e in events] == [JobEventType.QUEUED.value]
    finally:
        get_settings.cache_clear()


@pytest.mark.integration
@pytest.mark.parametrize("bad_target", ["cloud", " CLOUD ", "self_hosted", "", "GPU"])
def test_submit_job_rejects_invalid_target_worker_type(client: TestClient, bad_target: str) -> None:
    _, project_id, revision_id = _create_sealed_project_revision(client)
    res = client.post(
        "/api/v1/jobs",
        json=_submit_job_payload(project_id, revision_id, bad_target),
        headers=CSRF_HEADERS,
    )
    assert res.status_code == 422, res.text


@pytest.mark.integration
def test_idempotent_replay_cloud_job_does_not_reenqueue(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, project_id, revision_id = _create_sealed_project_revision(client)
    enqueued: list[uuid.UUID] = []
    monkeypatch.setenv("VLSI_EVENT_BUS_BACKEND", "redis")
    monkeypatch.setenv("VLSI_CELERY_TASK_ALWAYS_EAGER", "false")
    get_settings.cache_clear()
    monkeypatch.setattr("app.routes.jobs.enqueue_reference_job", enqueued.append)

    try:
        payload = _submit_job_payload(
            project_id, revision_id, "CLOUD", idempotency_key="cloud-idem-001"
        )
        first = client.post("/api/v1/jobs", json=payload, headers=CSRF_HEADERS)
        assert first.status_code == 201, first.text
        job_id = uuid.UUID(first.json()["id"])

        second = client.post("/api/v1/jobs", json=payload, headers=CSRF_HEADERS)
        assert second.status_code == 200, second.text
        assert second.headers.get("X-Idempotent-Replay") == "true"
        assert uuid.UUID(second.json()["id"]) == job_id
        assert enqueued == [job_id]
    finally:
        get_settings.cache_clear()


@pytest.mark.integration
@pytest.mark.parametrize(
    "exc_factory",
    [
        lambda: redis.ConnectionError("broker unavailable"),
        lambda: RuntimeError("unexpected enqueue failure"),
    ],
)
def test_redis_enqueue_failure_on_submit_leaves_job_queued(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    exc_factory: Any,
) -> None:
    _, project_id, revision_id = _create_sealed_project_revision(client)
    monkeypatch.setenv("VLSI_EVENT_BUS_BACKEND", "redis")
    monkeypatch.setenv("VLSI_CELERY_TASK_ALWAYS_EAGER", "false")
    get_settings.cache_clear()

    def _boom(*_args: Any, **_kwargs: Any) -> Any:
        raise exc_factory()

    monkeypatch.setattr(celery_module.execute_reference_task, "apply_async", _boom)
    try:
        with caplog.at_level(logging.WARNING, logger="vlsi.celery"):
            res = client.post(
                "/api/v1/jobs",
                json=_submit_job_payload(project_id, revision_id, "CLOUD"),
                headers=CSRF_HEADERS,
            )
        assert res.status_code == 201, res.text
        data = res.json()
        assert data["status"] == JobStatus.QUEUED.value
        assert data["worker_id"] is None
        assert any(data["id"] in rec.getMessage() for rec in caplog.records)
    finally:
        get_settings.cache_clear()


@pytest.mark.integration
def test_redis_enqueue_failure_during_recovery_does_not_crash(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _, project_id, revision_id = _create_sealed_project_revision(client)
    res = client.post(
        "/api/v1/jobs",
        json=_submit_job_payload(project_id, revision_id, "CLOUD"),
        headers=CSRF_HEADERS,
    )
    assert res.status_code == 201, res.text
    job_id = uuid.UUID(res.json()["id"])

    db = get_session_factory()()
    try:
        job = db.get(EdaJob, job_id)
        assert job is not None
        now = utcnow()
        job.status = JobStatus.RUNNING
        job.worker_id = None
        job.claimed_at = now - timedelta(seconds=30)
        job.started_at = now - timedelta(seconds=25)
        job.lease_expires_at = now - timedelta(seconds=10)
        db.commit()
    finally:
        db.close()

    fake = _FakeRedis()
    monkeypatch.setenv("VLSI_EVENT_BUS_BACKEND", "redis")
    monkeypatch.setenv("VLSI_CELERY_TASK_ALWAYS_EAGER", "false")
    get_settings.cache_clear()
    monkeypatch.setattr(redis.Redis, "from_url", classmethod(lambda cls, *_a, **_kw: fake))

    def _boom(*_args: Any, **_kwargs: Any) -> Any:
        raise redis.ConnectionError("redis down during recovery enqueue")

    monkeypatch.setattr(celery_module.execute_reference_task, "apply_async", _boom)
    try:
        with caplog.at_level(logging.WARNING, logger="vlsi.celery"):
            summary = celery_module.recover_stale_task()
        assert summary["jobs_requeued"] == 1
        assert any(str(job_id) in rec.getMessage() for rec in caplog.records)

        db = get_session_factory()()
        try:
            job = db.get(EdaJob, job_id)
            assert job is not None
            assert job.status == JobStatus.QUEUED
            assert job.retry_count == 1
            assert job.worker_id is None
        finally:
            db.close()
    finally:
        get_settings.cache_clear()


@pytest.mark.integration
@pytest.mark.parametrize("target_worker_type", [None, "CLOUD"])
def test_celery_task_retry_and_redelivery_runs_once(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    target_worker_type: str | None,
) -> None:
    _, project_id, revision_id = _create_sealed_project_revision(client)
    res = client.post(
        "/api/v1/jobs",
        json=_submit_job_payload(project_id, revision_id, target_worker_type),
        headers=CSRF_HEADERS,
    )
    assert res.status_code == 201, res.text
    job_id = res.json()["id"]

    lock = threading.Lock()
    run_calls = 0
    real_run = ref_task.run_manifest_digest

    def _counting_run(*args: Any, **kwargs: Any) -> ref_task.ReferenceExecutionResult:
        nonlocal run_calls
        with lock:
            run_calls += 1
        return real_run(*args, **kwargs)

    monkeypatch.setattr(ref_task, "run_manifest_digest", _counting_run)

    barrier = threading.Barrier(2)

    def _invoke_task() -> dict[str, str]:
        barrier.wait(timeout=5)
        return celery_module.execute_reference_task.run(job_id)  # type: ignore[attr-defined]

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: _invoke_task(), range(2)))

    assert all(r["job_id"] == job_id for r in results)
    assert all(
        r["status"] in (JobStatus.CLAIMED.value, JobStatus.RUNNING.value, JobStatus.SUCCESS.value)
        for r in results
    )

    # Sequential Celery retry/redelivery after completion must also be a no-op.
    replay = celery_module.execute_reference_task.run(job_id)  # type: ignore[attr-defined]
    assert replay == {"job_id": job_id, "status": JobStatus.SUCCESS.value}

    assert run_calls == 1
    _assert_job_events_and_artifact(client, job_id)

    db = get_session_factory()()
    try:
        arts = db.execute(select(Artifact).where(Artifact.job_id == uuid.UUID(job_id))).all()
        assert len(arts) == 1
        events = (
            db.execute(select(JobEvent).where(JobEvent.job_id == uuid.UUID(job_id))).scalars().all()
        )
        assert [e.event_type for e in events].count(JobEventType.COMPLETED) == 1
    finally:
        db.close()


@pytest.mark.integration
def test_manual_recover_reenqueues_cloud_and_unpinned_not_self_hosted(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, project_id, revision_id = _create_sealed_project_revision(client)
    job_ids: dict[str, uuid.UUID] = {}
    for label, target in (
        ("unpinned", None),
        ("cloud", "CLOUD"),
        ("self_hosted", "SELF_HOSTED"),
    ):
        res = client.post(
            "/api/v1/jobs",
            json=_submit_job_payload(project_id, revision_id, target),
            headers=CSRF_HEADERS,
        )
        assert res.status_code == 201, res.text
        job_ids[label] = uuid.UUID(res.json()["id"])

    db = get_session_factory()()
    try:
        now = utcnow()
        for jid in job_ids.values():
            job = db.get(EdaJob, jid)
            assert job is not None
            job.status = JobStatus.RUNNING
            job.claimed_at = now - timedelta(seconds=30)
            job.started_at = now - timedelta(seconds=25)
            job.lease_expires_at = now - timedelta(seconds=10)
        db.commit()
    finally:
        db.close()

    enqueued: list[uuid.UUID] = []
    monkeypatch.setattr("app.routes.workers.enqueue_reference_job", enqueued.append)

    rec = client.post("/api/v1/workers/recover", headers=CSRF_HEADERS)
    assert rec.status_code == 200, rec.text
    assert rec.json()["jobs_requeued"] == 3
    assert set(enqueued) == {job_ids["unpinned"], job_ids["cloud"]}
    assert job_ids["self_hosted"] not in enqueued


@pytest.mark.integration
def test_stranded_queued_job_reenqueue_respects_age_target_and_cooldown(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    org_id, project_id, revision_id = _create_sealed_project_revision(client)
    cooldown = max(get_settings().job_lease_seconds, 120)
    now = utcnow()
    aged_at = now - timedelta(seconds=cooldown + 30)
    fresh_at = now - timedelta(seconds=10)

    prov = client.post(
        "/api/v1/workers/provision",
        json={"organization_id": org_id, "name": "sh-assigned", "hostname": "sh.local"},
        headers=CSRF_HEADERS,
    )
    assert prov.status_code == 201, prov.text
    assigned_worker_id = uuid.UUID(prov.json()["worker"]["id"])

    specs: list[tuple[str, str | None, Any, uuid.UUID | None, bool]] = [
        ("aged_cloud", "CLOUD", aged_at, None, True),
        ("aged_none", None, aged_at, None, True),
        ("aged_empty", "", aged_at, None, True),
        ("fresh_cloud", "CLOUD", fresh_at, None, False),
        ("aged_sh", "SELF_HOSTED", aged_at, None, False),
        ("aged_lower", "cloud", aged_at, None, False),
        ("aged_ws", "   ", aged_at, None, False),
        ("aged_owned", "CLOUD", aged_at, assigned_worker_id, False),
    ]
    created: dict[str, uuid.UUID] = {}
    expected_ids: set[uuid.UUID] = set()

    for name, target, queued_at, owner_id, should_enqueue in specs:
        api_target = target if target in (None, "CLOUD", "SELF_HOSTED") else "CLOUD"
        res = client.post(
            "/api/v1/jobs",
            json=_submit_job_payload(project_id, revision_id, api_target),
            headers=CSRF_HEADERS,
        )
        assert res.status_code == 201, res.text
        jid = uuid.UUID(res.json()["id"])
        created[name] = jid
        if should_enqueue:
            expected_ids.add(jid)

        db = get_session_factory()()
        try:
            job = db.get(EdaJob, jid)
            assert job is not None
            job.status = JobStatus.QUEUED
            job.queued_at = queued_at
            job.worker_id = owner_id
            job.payload_json = {**job.payload_json, "target_worker_type": target}
            db.commit()
        finally:
            db.close()

    fake = _FakeRedis()
    enqueued: list[uuid.UUID] = []
    monkeypatch.setenv("VLSI_EVENT_BUS_BACKEND", "redis")
    monkeypatch.setenv("VLSI_CELERY_TASK_ALWAYS_EAGER", "false")
    get_settings.cache_clear()
    monkeypatch.setattr(redis.Redis, "from_url", classmethod(lambda cls, *_a, **_kw: fake))
    monkeypatch.setattr(celery_module, "enqueue_reference_job", enqueued.append)

    try:
        # First tick re-enqueues only aged unpinned/CLOUD unowned jobs and sets NX cooldown.
        celery_module.recover_stale_task()
        assert set(enqueued) == expected_ids
        assert len(enqueued) == len(expected_ids)
        for name, jid in created.items():
            key = f"{celery_module.STRANDED_JOB_REENQUEUE_PREFIX}{jid}"
            if jid in expected_ids:
                assert fake.get(key) == b"1", name
                assert fake.ttls[key] == cooldown
            else:
                assert fake.get(key) is None, name

        # Second tick within cooldown window must NOT re-enqueue anything.
        celery_module.recover_stale_task()
        assert len(enqueued) == len(expected_ids)

        # Once one job's cooldown expires, only that job is re-enqueued again.
        expired_key = f"{celery_module.STRANDED_JOB_REENQUEUE_PREFIX}{created['aged_cloud']}"
        fake.delete(expired_key)
        celery_module.recover_stale_task()
        assert enqueued[-1] == created["aged_cloud"]
        assert len(enqueued) == len(expected_ids) + 1
    finally:
        get_settings.cache_clear()


@pytest.mark.integration
def test_stranded_queued_cursor_pagination_and_failure_short_cooldown(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, project_id, revision_id = _create_sealed_project_revision(
        client, email="cursor-pag@vlsi.example.com"
    )
    cooldown = max(get_settings().job_lease_seconds, 120)
    short_cooldown = min(cooldown, 15)
    base_time = utcnow() - timedelta(seconds=cooldown + 200)

    # Create 56 aged QUEUED CLOUD jobs; first 55 are already in cooldown, 56th is fresh to dispatch.
    job_ids: list[uuid.UUID] = []
    for idx in range(56):
        res = client.post(
            "/api/v1/jobs",
            json=_submit_job_payload(project_id, revision_id, "CLOUD"),
            headers=CSRF_HEADERS,
        )
        assert res.status_code == 201, res.text
        jid = uuid.UUID(res.json()["id"])
        job_ids.append(jid)
        db = get_session_factory()()
        try:
            job = db.get(EdaJob, jid)
            assert job is not None
            job.status = JobStatus.QUEUED
            job.worker_id = None
            job.queued_at = base_time + timedelta(seconds=idx)
            db.commit()
        finally:
            db.close()

    fake = _FakeRedis()
    for jid in job_ids[:55]:
        fake.set(f"{celery_module.STRANDED_JOB_REENQUEUE_PREFIX}{jid}", "1", nx=True, ex=cooldown)

    monkeypatch.setenv("VLSI_EVENT_BUS_BACKEND", "redis")
    monkeypatch.setenv("VLSI_CELERY_TASK_ALWAYS_EAGER", "false")
    get_settings.cache_clear()
    monkeypatch.setattr(redis.Redis, "from_url", classmethod(lambda cls, *_a, **_kw: fake))

    enqueued: list[uuid.UUID] = []
    monkeypatch.setattr(
        celery_module, "enqueue_reference_job", lambda jid: enqueued.append(jid) or True
    )
    try:
        celery_module.recover_stale_task()
        # Must paginate past all 55 cooled-down older jobs and dispatch job #56.
        assert enqueued == [job_ids[55]]
        k56 = f"{celery_module.STRANDED_JOB_REENQUEUE_PREFIX}{job_ids[55]}"
        assert fake.ttls[k56] == cooldown

        # When publish fails (returns False), cooldown uses short backoff instead of full 120s.
        fake.delete(k56)
        monkeypatch.setattr(celery_module, "enqueue_reference_job", lambda _jid: False)
        celery_module.recover_stale_task()
        assert fake.ttls[k56] == short_cooldown
    finally:
        get_settings.cache_clear()
