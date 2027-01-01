"""Comprehensive regression tests for M1 Review Closure audit fixes."""

from __future__ import annotations

import asyncio
import os
import threading
import time
import uuid
from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
from apps.api.tests.conftest import CSRF_HEADERS, register_and_login
from fastapi.testclient import TestClient
from sqlalchemy import event as sa_event
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError

from app.config import Settings, get_settings
from app.database import Base, build_engine, get_session_factory, reset_db_state, utcnow
from app.errors import AppError
from app.main import create_app
from app.models import (
    Artifact,
    DesignRevision,
    EdaJob,
    JobStatus,
    Project,
    RevisionStatus,
    SourceFile,
    Worker,
)
from app.routes import revisions as revisions_route
from app.routes import ws as ws_route
from app.services import job_service
from app.services.event_bus import event_bus, project_channel
from app.services.storage import LocalStorageBackend, S3StorageBackend, set_storage_override


class _FakeS3Store:
    """Minimal in-memory S3 mock capturing PUT/DELETE activity and pause hooks."""

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.put_calls: list[str] = []
        self.delete_calls: list[str] = []
        self.put_hook: Any = None
        self.delete_error: Exception | None = None

    def put_object(self, *, Bucket: str, Key: str, Body: bytes, **_kwargs: Any) -> dict[str, Any]:
        _ = Bucket
        self.objects[Key] = Body
        self.put_calls.append(Key)
        if self.put_hook is not None:
            self.put_hook(Key)
        return {"ETag": "etag"}

    def get_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        _ = Bucket
        if Key not in self.objects:
            raise FileNotFoundError(Key)
        raw = self.objects[Key]
        return {"Body": type("_Body", (), {"read": lambda self: raw})()}

    def delete_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        _ = Bucket
        self.delete_calls.append(Key)
        if self.delete_error is not None:
            raise self.delete_error
        self.objects.pop(Key, None)
        return {}

    def head_bucket(self, *, Bucket: str) -> dict[str, Any]:
        _ = Bucket
        return {}


class _FakeWsConnection:
    """In-process WebSocket double sharing the current asyncio event loop."""

    def __init__(self, *, cookies: dict[str, str]) -> None:
        self.headers: dict[str, str] = {}
        self.cookies = cookies
        self.accepted = asyncio.Event()
        self.closed_code: int | None = None
        self.closed_reason: str | None = None
        self.messages: list[dict[str, Any]] = []
        self.received = asyncio.Event()

    async def accept(self) -> None:
        self.accepted.set()

    async def close(self, code: int = 1000, reason: str = "") -> None:
        self.closed_code = code
        self.closed_reason = reason

    async def send_json(self, data: dict[str, Any]) -> None:
        self.messages.append(data)
        self.received.set()


def _make_pg_integrity_error(constraint_name: str, sqlstate: str = "23505") -> IntegrityError:
    diag = type("_Diag", (), {"constraint_name": constraint_name})()
    orig = type("_Orig", (Exception,), {"sqlstate": sqlstate, "pgcode": sqlstate, "diag": diag})(
        f"duplicate key value violates unique constraint {constraint_name}"
    )
    return IntegrityError("INSERT ...", {}, orig)


def _setup_owner_org_project(
    client: TestClient,
    *,
    email: str,
    name: str = "Closure Owner",
    visibility: str = "ORGANIZATION",
    auto_seal: bool = False,
) -> tuple[str, str, str]:
    register_and_login(client, email, name)
    org_id = client.get("/api/v1/organizations").json()["items"][0]["id"]
    proj = client.post(
        "/api/v1/projects",
        json={
            "organization_id": org_id,
            "name": f"Closure Chip {uuid.uuid4().hex[:6]}",
            "visibility": visibility,
        },
        headers=CSRF_HEADERS,
    )
    assert proj.status_code == 201, proj.text
    project_id = proj.json()["id"]
    rev = client.post(
        f"/api/v1/projects/{project_id}/revisions",
        json={"label": "r1", "auto_seal": auto_seal},
        headers=CSRF_HEADERS,
    )
    assert rev.status_code == 201, rev.text
    return org_id, project_id, rev.json()["id"]


@pytest.fixture()
def pg_env(tmp_path: Path) -> Generator[dict[str, Any], None, None]:
    pg_url = os.environ.get("VLSI_TEST_POSTGRES_URL")
    if not pg_url:
        pytest.skip("VLSI_TEST_POSTGRES_URL not set")

    schema = f"m1_closure_{uuid.uuid4().hex[:12]}"
    prev_db_url = os.environ.get("VLSI_DATABASE_URL")
    admin_engine = build_engine(pg_url)
    engine: Any = None
    schema_created = False
    try:
        with admin_engine.connect() as conn:
            conn.execute(text(f'CREATE SCHEMA "{schema}"'))
            conn.commit()
        schema_created = True

        url = make_url(pg_url)
        existing_opts = str(url.query.get("options", "")).strip()
        merged_opts = f"{existing_opts} -csearch_path={schema}".strip()
        scoped_url = url.update_query_dict({"options": merged_opts}).render_as_string(
            hide_password=False
        )

        os.environ["VLSI_DATABASE_URL"] = scoped_url
        get_settings.cache_clear()

        engine = build_engine(scoped_url)
        storage = LocalStorageBackend(tmp_path / "pg_closure_storage")
        Base.metadata.create_all(bind=engine)
        reset_db_state(engine)
        set_storage_override(storage)
        app = create_app()
        yield {"app": app, "engine": engine, "schema": schema, "storage": storage}
    finally:
        set_storage_override(None)
        reset_db_state(None)
        if engine is not None:
            engine.dispose()
        try:
            if schema_created:
                with admin_engine.connect() as conn:
                    conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
                    conn.commit()
        finally:
            admin_engine.dispose()
        if prev_db_url is None:
            os.environ.pop("VLSI_DATABASE_URL", None)
        else:
            os.environ["VLSI_DATABASE_URL"] = prev_db_url
        get_settings.cache_clear()


@pytest.mark.integration
def test_worker_heartbeat_updates_workers_before_eda_jobs(client: TestClient) -> None:
    """Verify [H1]/[M2] fix: workers updated first, then EdaJob locked ORDER BY id ASC."""
    org_id, project_id, rev_id = _setup_owner_org_project(
        client, email="hb-order@vlsi.example.com", auto_seal=True
    )
    for _ in range(2):
        job_res = client.post(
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
    prov = client.post(
        "/api/v1/workers/provision",
        json={"organization_id": org_id, "name": "hb-order-w", "hostname": "hb.local"},
        headers=CSRF_HEADERS,
    ).json()
    wh = {"X-Worker-Token": prov["worker_token"]}
    assert (
        client.post(
            "/api/v1/workers/register",
            json={"name": "hb-order-w", "hostname": "hb.local"},
            headers=wh,
        ).status_code
        == 200
    )
    assert client.post("/api/v1/workers/jobs/claim", headers=wh).status_code == 200
    assert client.post("/api/v1/workers/jobs/claim", headers=wh).status_code == 200

    sql_statements: list[str] = []
    engine = get_session_factory().kw["bind"]

    def _capture(_conn: Any, _cur: Any, stmt: str, *_args: Any) -> None:
        sql_statements.append(stmt)

    sa_event.listen(engine, "before_cursor_execute", _capture)
    try:
        hb = client.post(
            "/api/v1/workers/heartbeat",
            json={"status": "BUSY", "resources_json": {"cpu": 4}},
            headers=wh,
        )
        assert hb.status_code == 200, hb.text
    finally:
        sa_event.remove(engine, "before_cursor_execute", _capture)

    normalized = [" ".join(s.upper().split()) for s in sql_statements]
    worker_update_idx = next(i for i, s in enumerate(normalized) if s.startswith("UPDATE WORKERS "))
    ordered_job_select_idx = next(
        i
        for i, s in enumerate(normalized)
        if s.startswith("SELECT ") and " FROM EDA_JOBS " in s and "ORDER BY EDA_JOBS.ID ASC" in s
    )
    job_update_idx = next(i for i, s in enumerate(normalized) if s.startswith("UPDATE EDA_JOBS "))
    assert worker_update_idx < ordered_job_select_idx < job_update_idx, normalized


@pytest.mark.postgres
def test_pg_worker_heartbeat_vs_recovery_no_deadlock(pg_env: dict[str, Any]) -> None:
    """Live PG 16 race: multi-job worker_heartbeat vs recovery preserve Worker->EdaJob id ASC."""
    app = pg_env["app"]
    session_factory = get_session_factory()
    with TestClient(app) as client:
        org_id, project_id, rev_id = _setup_owner_org_project(
            client, email="pg-hb-race@vlsi.example.com", auto_seal=True
        )
        job_ids: list[uuid.UUID] = []
        for _ in range(2):
            job_res = client.post(
                "/api/v1/jobs",
                json={
                    "project_id": project_id,
                    "revision_id": rev_id,
                    "job_type": "REFERENCE",
                    "target_worker_type": "SELF_HOSTED",
                },
                headers=CSRF_HEADERS,
            ).json()
            job_ids.append(uuid.UUID(job_res["id"]))
        prov = client.post(
            "/api/v1/workers/provision",
            json={"organization_id": org_id, "name": "pg-hb-w", "hostname": "pg-hb.local"},
            headers=CSRF_HEADERS,
        ).json()
        worker_id = uuid.UUID(prov["worker"]["id"])
        worker_token = prov["worker_token"]
        wh = {"X-Worker-Token": worker_token}
        assert (
            client.post(
                "/api/v1/workers/register",
                json={"name": "pg-hb-w", "hostname": "pg-hb.local"},
                headers=wh,
            ).status_code
            == 200
        )
        assert client.post("/api/v1/workers/jobs/claim", headers=wh).status_code == 200
        assert client.post("/api/v1/workers/jobs/claim", headers=wh).status_code == 200

        # Keep worker heartbeat fresh so recover skips Worker lock and races directly
        # across multiple expired EdaJob rows in id ASC order vs worker_heartbeat.
        db = session_factory()
        try:
            worker = db.get(Worker, worker_id)
            assert worker is not None
            worker.last_heartbeat_at = utcnow()
            for jid in job_ids:
                job = db.get(EdaJob, jid)
                assert job is not None
                job.lease_expires_at = utcnow() - timedelta(seconds=10)
            db.commit()
        finally:
            db.close()

        barrier = threading.Barrier(2)

        def _do_heartbeat() -> int:
            with TestClient(app) as c:
                barrier.wait(timeout=5)
                res = c.post(
                    "/api/v1/workers/heartbeat",
                    json={"status": "BUSY", "resources_json": {"cpu": 8}},
                    headers=wh,
                )
                return res.status_code

        def _do_recover() -> dict[str, int]:
            s = session_factory()
            try:
                barrier.wait(timeout=5)
                summary = job_service.recover_stale_jobs_and_workers(s)
                s.commit()
                return summary
            finally:
                s.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            f_hb = pool.submit(_do_heartbeat)
            f_rec = pool.submit(_do_recover)
            assert f_hb.result(timeout=10) == 200
            _ = f_rec.result(timeout=10)


@pytest.mark.integration
async def test_upload_rechecks_rbac_under_lock_and_cleans_s3_on_visibility_flip(
    isolated_env: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Audit A [M1]: Engineer revoked via ORGANIZATION->PRIVATE during S3 PUT fails 403."""
    app = isolated_env["app"]
    fake_s3 = _FakeS3Store()
    monkeypatch.setenv("VLSI_STORAGE_BACKEND", "s3")
    get_settings.cache_clear()
    backend = S3StorageBackend.__new__(S3StorageBackend)
    backend.bucket = "closure-test"
    backend._client = cast(Any, fake_s3)
    set_storage_override(backend)

    entered = threading.Event()
    release = threading.Event()

    def _pause_put(_key: str) -> None:
        entered.set()
        assert release.wait(timeout=5.0)

    fake_s3.put_hook = _pause_put

    try:
        with (
            TestClient(app) as owner_client,  # type: ignore[arg-type]
            TestClient(app) as eng_client,  # type: ignore[arg-type]
        ):
            org_id, proj_id, rev_id = _setup_owner_org_project(
                owner_client,
                email="rbac-owner@vlsi.example.com",
                visibility="ORGANIZATION",
            )
            eng_email = f"eng-{uuid.uuid4().hex[:6]}@vlsi.example.com"
            register_and_login(eng_client, eng_email, "Org Engineer")
            assert (
                owner_client.post(
                    f"/api/v1/organizations/{org_id}/members",
                    json={"email": eng_email, "role": "ENGINEER"},
                    headers=CSRF_HEADERS,
                ).status_code
                == 201
            )
            eng_cookies = dict(eng_client.cookies.items())

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),  # type: ignore[arg-type]
            base_url="http://testserver",
            cookies=eng_cookies,
        ) as eng_ac:
            up_task = asyncio.create_task(
                eng_ac.post(
                    f"/api/v1/revisions/{rev_id}/files",
                    files={"file": ("secret.sv", b"module secret; endmodule\n", "text/plain")},
                    data={"relative_path": "rtl/secret.sv"},
                    headers=CSRF_HEADERS,
                )
            )
            deadline = time.monotonic() + 3.0
            while not entered.is_set():
                assert time.monotonic() < deadline
                await asyncio.sleep(0.01)

            with TestClient(app) as owner_c:  # type: ignore[arg-type]
                _login_existing(owner_c, "rbac-owner@vlsi.example.com")
                patch = owner_c.patch(
                    f"/api/v1/projects/{proj_id}",
                    json={"visibility": "PRIVATE"},
                    headers=CSRF_HEADERS,
                )
                assert patch.status_code == 200, patch.text

            release.set()
            up_res = await up_task
            assert up_res.status_code == 403, up_res.text
            assert len(fake_s3.put_calls) == 1
            assert fake_s3.delete_calls == fake_s3.put_calls
            assert fake_s3.objects == {}

        db = get_session_factory()()
        try:
            assert db.execute(select(SourceFile)).scalars().all() == []
        finally:
            db.close()
    finally:
        set_storage_override(None)
        get_settings.cache_clear()


@pytest.mark.integration
def test_seal_revision_rechecks_rbac_under_lock(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = client.app
    with TestClient(app) as eng_client:  # type: ignore[arg-type]
        org_id, proj_id, rev_id = _setup_owner_org_project(
            client, email="seal-rbac-owner@vlsi.example.com", visibility="ORGANIZATION"
        )
        eng_email = f"seal-eng-{uuid.uuid4().hex[:6]}@vlsi.example.com"
        register_and_login(eng_client, eng_email, "Seal Eng")
        assert (
            client.post(
                f"/api/v1/organizations/{org_id}/members",
                json={"email": eng_email, "role": "ENGINEER"},
                headers=CSRF_HEADERS,
            ).status_code
            == 201
        )

        flipped = False

        orig_require = revisions_route.require_project_role
        call_count = 0

        def _flip_after_precheck(db: Any, proj: Project, uid: uuid.UUID, role: Any) -> Any:
            nonlocal call_count, flipped
            call_count += 1
            res = orig_require(db, proj, uid, role)
            if call_count == 1 and not flipped:
                flipped = True
                # Flip visibility cleanly between pre-check and locked re-check.
                patch_res = client.patch(
                    f"/api/v1/projects/{proj_id}",
                    json={"visibility": "PRIVATE"},
                    headers=CSRF_HEADERS,
                )
                assert patch_res.status_code == 200
            return res

        monkeypatch.setattr(revisions_route, "require_project_role", _flip_after_precheck)
        seal_res = eng_client.post(f"/api/v1/revisions/{rev_id}/seal", headers=CSRF_HEADERS)
        assert seal_res.status_code == 403, seal_res.text

        db = get_session_factory()()
        try:
            rev = db.get(DesignRevision, uuid.UUID(rev_id))
            assert rev is not None
            assert rev.status == RevisionStatus.OPEN
        finally:
            db.close()


@pytest.mark.postgres
def test_pg_unauthorized_delete_project_rejected_without_waiting_on_lock(
    pg_env: dict[str, Any],
) -> None:
    app = pg_env["app"]
    engine = pg_env["engine"]
    with (
        TestClient(app) as owner_c,
        TestClient(app) as outsider_c,
    ):
        _, project_id, _ = _setup_owner_org_project(owner_c, email="pg-del-owner@vlsi.example.com")
        register_and_login(outsider_c, "pg-del-outsider@vlsi.example.com", "Outsider")

        with engine.connect() as conn:
            tx = conn.begin()
            try:
                assert (
                    conn.execute(
                        select(Project).where(Project.id == uuid.UUID(project_id)).with_for_update()
                    ).scalar_one_or_none()
                    is not None
                )
                t0 = time.monotonic()
                res = outsider_c.delete(f"/api/v1/projects/{project_id}", headers=CSRF_HEADERS)
                elapsed = time.monotonic() - t0
                assert res.status_code == 403, res.text
                assert elapsed < 2.0
            finally:
                tx.rollback()


@pytest.mark.integration
def test_concurrent_unique_constraint_routes_and_idempotent_job_race(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    org_id, project_id, rev_id = _setup_owner_org_project(
        client, email="uniq-owner@vlsi.example.com", auto_seal=True
    )

    # 1) create_job route recovery on uq_job_project_idempotency
    idem_key = f"idem-{uuid.uuid4().hex}"
    orig_submit = job_service.submit_job
    win_res = client.post(
        "/api/v1/jobs",
        json={
            "project_id": project_id,
            "revision_id": rev_id,
            "job_type": "REFERENCE",
            "idempotency_key": idem_key,
        },
        headers=CSRF_HEADERS,
    )
    assert win_res.status_code == 201, win_res.text
    winner_id = win_res.json()["id"]

    monkeypatch.setattr(
        "app.routes.jobs.submit_job",
        lambda *_a, **_kw: (_ for _ in ()).throw(
            _make_pg_integrity_error("uq_job_project_idempotency")
        ),
    )
    try:
        replay_res = client.post(
            "/api/v1/jobs",
            json={
                "project_id": project_id,
                "revision_id": rev_id,
                "job_type": "REFERENCE",
                "idempotency_key": idem_key,
            },
            headers=CSRF_HEADERS,
        )
        assert replay_res.status_code == 200, replay_res.text
        assert replay_res.headers.get("X-Idempotent-Replay") == "true"
        assert replay_res.json()["id"] == winner_id
    finally:
        monkeypatch.setattr("app.routes.jobs.submit_job", orig_submit)

    # 2) create_project uq_project_org_slug -> 409 PROJECT_SLUG_EXISTS
    from sqlalchemy.orm import Session

    orig_commit = Session.commit
    raise_next: list[IntegrityError] = []

    def _inject_commit_conflict(self: Session) -> None:
        if raise_next:
            err = raise_next.pop(0)
            raise err
        orig_commit(self)

    monkeypatch.setattr(Session, "commit", _inject_commit_conflict)

    raise_next.append(_make_pg_integrity_error("uq_project_org_slug"))
    p_dup = client.post(
        "/api/v1/projects",
        json={"organization_id": org_id, "name": "Slug Race Chip"},
        headers=CSRF_HEADERS,
    )
    assert p_dup.status_code == 409, p_dup.text
    assert p_dup.json()["error"]["code"] == "PROJECT_SLUG_EXISTS"

    # 3) register ix_users_email -> 409 EMAIL_ALREADY_REGISTERED
    raise_next.append(_make_pg_integrity_error("ix_users_email"))
    r_dup = client.post(
        "/api/v1/auth/register",
        json={
            "email": f"dup-{uuid.uuid4().hex[:6]}@vlsi.example.com",
            "full_name": "Dup Reg",
            "password": "StrongPass#2026",
        },
        headers=CSRF_HEADERS,
    )
    assert r_dup.status_code == 409, r_dup.text
    assert r_dup.json()["error"]["code"] == "EMAIL_ALREADY_REGISTERED"

    # 4) add_organization_member uq_org_member_org_user -> 409 MEMBER_ALREADY_EXISTS
    with TestClient(client.app) as invitee_c:  # type: ignore[arg-type]
        inv_email = f"inv-{uuid.uuid4().hex[:6]}@vlsi.example.com"
        register_and_login(invitee_c, inv_email, "Invitee")
        raise_next.append(_make_pg_integrity_error("uq_org_member_org_user"))
        m_dup = client.post(
            f"/api/v1/organizations/{org_id}/members",
            json={"email": inv_email, "role": "VIEWER"},
            headers=CSRF_HEADERS,
        )
        assert m_dup.status_code == 409, m_dup.text
        assert m_dup.json()["error"]["code"] == "MEMBER_ALREADY_EXISTS"

    # 5) create_pdk uq_pdk_org_slug -> 409 PDK_EXISTS
    raise_next.append(_make_pg_integrity_error("uq_pdk_org_slug"))
    pdk_dup = client.post(
        "/api/v1/pdks",
        json={
            "organization_id": org_id,
            "name": "Test PDK",
            "slug": "test_pdk_race",
            "version": "1.0.0",
        },
        headers=CSRF_HEADERS,
    )
    assert pdk_dup.status_code == 409, pdk_dup.text
    assert pdk_dup.json()["error"]["code"] == "PDK_EXISTS"

    # 6) create_organization explicit slug -> 409 ORG_SLUG_TAKEN; auto slug retries and succeeds!
    raise_next.append(_make_pg_integrity_error("ix_organizations_slug"))
    org_explicit = client.post(
        "/api/v1/organizations",
        json={"name": "Explicit Org", "slug": f"exp-{uuid.uuid4().hex[:6]}"},
        headers=CSRF_HEADERS,
    )
    assert org_explicit.status_code == 409, org_explicit.text
    assert org_explicit.json()["error"]["code"] == "ORG_SLUG_TAKEN"

    raise_next.append(_make_pg_integrity_error("ix_organizations_slug"))
    org_auto = client.post(
        "/api/v1/organizations",
        json={"name": f"Auto Retry Org {uuid.uuid4().hex[:6]}"},
        headers=CSRF_HEADERS,
    )
    assert org_auto.status_code == 201, org_auto.text


@pytest.mark.postgres
def test_pg_concurrent_job_submit_idempotency_key_no_500(pg_env: dict[str, Any]) -> None:
    app = pg_env["app"]
    with TestClient(app) as client:
        _, project_id, rev_id = _setup_owner_org_project(
            client, email="pg-idem@vlsi.example.com", auto_seal=True
        )
        idem_key = f"pg-idem-{uuid.uuid4().hex}"
        barrier = threading.Barrier(2)

        def _submit() -> tuple[int, str, str | None]:
            with TestClient(app) as c:
                for k, v in client.cookies.items():
                    c.cookies.set(k, v)
                barrier.wait(timeout=5)
                res = c.post(
                    "/api/v1/jobs",
                    json={
                        "project_id": project_id,
                        "revision_id": rev_id,
                        "job_type": "REFERENCE",
                        "target_worker_type": "SELF_HOSTED",
                        "idempotency_key": idem_key,
                    },
                    headers=CSRF_HEADERS,
                )
                return res.status_code, res.json()["id"], res.headers.get("X-Idempotent-Replay")

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: _submit(), range(2)))

        statuses = sorted(r[0] for r in results)
        ids = {r[1] for r in results}
        assert statuses == [200, 201], results
        assert len(ids) == 1, results
        assert any(r[0] == 200 and r[2] == "true" for r in results), results


@pytest.mark.integration
async def test_org_ws_stream_isolates_private_project_job_events(
    isolated_env: dict[str, object],
) -> None:
    """Audit B [M2]: Org non-project member must NEVER receive PRIVATE project job events."""
    app = isolated_env["app"]
    with (
        TestClient(app) as owner_c,  # type: ignore[arg-type]
        TestClient(app) as member_c,  # type: ignore[arg-type]
    ):
        org_id, private_proj_id, private_rev_id = _setup_owner_org_project(
            owner_c, email="ws-priv-owner@vlsi.example.com", visibility="PRIVATE", auto_seal=True
        )
        pub_proj = owner_c.post(
            "/api/v1/projects",
            json={
                "organization_id": org_id,
                "name": "Org Visible Chip",
                "visibility": "ORGANIZATION",
            },
            headers=CSRF_HEADERS,
        ).json()
        pub_rev = owner_c.post(
            f"/api/v1/projects/{pub_proj['id']}/revisions",
            json={"label": "r1", "auto_seal": True},
            headers=CSRF_HEADERS,
        ).json()

        member_email = f"ws-eng-{uuid.uuid4().hex[:6]}@vlsi.example.com"
        register_and_login(member_c, member_email, "Org Eng")
        assert (
            owner_c.post(
                f"/api/v1/organizations/{org_id}/members",
                json={"email": member_email, "role": "ENGINEER"},
                headers=CSRF_HEADERS,
            ).status_code
            == 201
        )
        cookie_name = get_settings().access_cookie_name
        member_cookie = member_c.cookies.get(cookie_name)
        assert member_cookie is not None

        fake_ws = _FakeWsConnection(cookies={cookie_name: member_cookie})
        ws_task = asyncio.create_task(ws_route.org_events_stream(cast(Any, fake_ws)))
        try:
            await asyncio.wait_for(fake_ws.accepted.wait(), timeout=2.0)
            pub_ch = project_channel(pub_proj["id"])
            priv_ch = project_channel(private_proj_id)
            deadline = time.monotonic() + 2.0
            while not event_bus._memory_subscribers.get(pub_ch):
                assert time.monotonic() < deadline
                await asyncio.sleep(0.01)
            assert not event_bus._memory_subscribers.get(priv_ch)

            # Submit job in PRIVATE project -> member WS must receive 0 messages.
            priv_job = owner_c.post(
                "/api/v1/jobs",
                json={
                    "project_id": private_proj_id,
                    "revision_id": private_rev_id,
                    "job_type": "REFERENCE",
                },
                headers=CSRF_HEADERS,
            ).json()
            await asyncio.sleep(0.05)
            assert fake_ws.messages == [], fake_ws.messages

            # Direct /ws/jobs/{private_job} must also close 4403 Forbidden.
            deny_ws = _FakeWsConnection(cookies={cookie_name: member_cookie})
            await ws_route.job_stream(cast(Any, deny_ws), priv_job["id"])
            assert deny_ws.closed_code == 4403

            # Submit job in ORGANIZATION project -> member WS receives events cleanly.
            pub_job = owner_c.post(
                "/api/v1/jobs",
                json={
                    "project_id": pub_proj["id"],
                    "revision_id": pub_rev["id"],
                    "job_type": "REFERENCE",
                },
                headers=CSRF_HEADERS,
            ).json()
            await asyncio.wait_for(fake_ws.received.wait(), timeout=1.0)
            assert any(m.get("job_id") == pub_job["id"] for m in fake_ws.messages)
            assert all(m.get("job_id") != priv_job["id"] for m in fake_ws.messages)
        finally:
            ws_task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await ws_task


@pytest.mark.integration
def test_execute_inline_handles_staging_failure_artifact_rollback_and_manifest_mismatch(
    isolated_env: dict[str, object],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Audit B [M4]: Staging failures, post-upload transition failures, and manifest errors."""
    app = isolated_env["app"]
    storage = LocalStorageBackend(tmp_path / "inline_hardening_storage")
    set_storage_override(storage)

    try:
        with TestClient(app) as client:  # type: ignore[arg-type]
            _, proj_id, rev_id = _setup_owner_org_project(
                client, email="inline-hard@vlsi.example.com", auto_seal=False
            )
            up = client.post(
                f"/api/v1/revisions/{rev_id}/files",
                files={"file": ("top.sv", b"module top; endmodule\n", "text/plain")},
                data={"relative_path": "rtl/top.sv"},
                headers=CSRF_HEADERS,
            )
            assert up.status_code == 201
            s0 = get_session_factory()()
            try:
                sf = s0.get(SourceFile, uuid.UUID(up.json()["id"]))
                assert sf is not None
                source_key = sf.storage_key
            finally:
                s0.close()
            assert (
                client.post(f"/api/v1/revisions/{rev_id}/seal", headers=CSRF_HEADERS).status_code
                == 200
            )

            # Missing blob during staging transitions cleanly to FAILED instead of hanging.
            monkeypatch.setenv("VLSI_CELERY_TASK_ALWAYS_EAGER", "false")
            get_settings.cache_clear()
            j1_res = client.post(
                "/api/v1/jobs",
                json={"project_id": proj_id, "revision_id": rev_id, "job_type": "REFERENCE"},
                headers=CSRF_HEADERS,
            )
            assert j1_res.status_code == 201
            j1_id = uuid.UUID(j1_res.json()["id"])

            orig_get_bytes = storage.get_bytes

            def _missing_get(key: str) -> bytes:
                if key == source_key:
                    raise AppError(404, "OBJECT_NOT_FOUND", "Simulated missing blob")
                return orig_get_bytes(key)

            monkeypatch.setattr(storage, "get_bytes", _missing_get)
            s1 = get_session_factory()()
            try:
                res1 = job_service.execute_reference_job_inline(s1, j1_id)
                assert res1.status == JobStatus.FAILED
                assert res1.error_code == "REFERENCE_EXECUTION_FAILED"
            finally:
                s1.close()
            monkeypatch.setattr(storage, "get_bytes", orig_get_bytes)

            # transition_job_status failure after artifact PUT deletes artifact blob.
            j2_res = client.post(
                "/api/v1/jobs",
                json={"project_id": proj_id, "revision_id": rev_id, "job_type": "REFERENCE"},
                headers=CSRF_HEADERS,
            )
            j2_id = uuid.UUID(j2_res.json()["id"])
            orig_transition = job_service.transition_job_status

            def _boom_on_success(
                db: Any, job: EdaJob, *, target_status: JobStatus, **kw: Any
            ) -> Any:
                if target_status == JobStatus.SUCCESS:
                    raise RuntimeError("Simulated DB transition failure")
                return orig_transition(db, job, target_status=target_status, **kw)

            monkeypatch.setattr(job_service, "transition_job_status", _boom_on_success)
            s2 = get_session_factory()()
            try:
                with pytest.raises(RuntimeError, match="Simulated DB transition failure"):
                    job_service.execute_reference_job_inline(s2, j2_id)
            finally:
                s2.close()
            monkeypatch.setattr(job_service, "transition_job_status", orig_transition)

            verify_db = get_session_factory()()
            try:
                assert (
                    verify_db.execute(select(Artifact).where(Artifact.job_id == j2_id))
                    .scalars()
                    .all()
                    == []
                )
                disk_files = [
                    p for p in (tmp_path / "inline_hardening_storage").rglob("*") if p.is_file()
                ]
                # Only the original source_file blob should exist; no orphaned artifact.
                assert len(disk_files) == 1
            finally:
                verify_db.close()

            # Missing source DB row against non-empty manifest fails exact verification.
            j3_res = client.post(
                "/api/v1/jobs",
                json={"project_id": proj_id, "revision_id": rev_id, "job_type": "REFERENCE"},
                headers=CSRF_HEADERS,
            )
            j3_id = uuid.UUID(j3_res.json()["id"])
            del_db = get_session_factory()()
            try:
                del_db.query(SourceFile).filter(
                    SourceFile.revision_id == uuid.UUID(rev_id)
                ).delete()
                del_db.commit()
            finally:
                del_db.close()

            s3 = get_session_factory()()
            try:
                res3 = job_service.execute_reference_job_inline(s3, j3_id)
                assert res3.status == JobStatus.FAILED
                assert res3.error_code == "REFERENCE_EXECUTION_FAILED"
                assert "missing_files" in (res3.error_message or "")
                assert (
                    s3.execute(select(Artifact).where(Artifact.job_id == j3_id)).scalars().all()
                    == []
                )
            finally:
                s3.close()
    finally:
        set_storage_override(None)
        get_settings.cache_clear()


@pytest.mark.integration
def test_production_safety_guard_openapi_and_csrf_header_enforcement(
    isolated_env: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Audit B [M5], [L1], [L4] checks."""
    # Strong production baseline passes.
    valid_prod = Settings(
        env="production",
        debug=False,
        jwt_secret_key="x9#K2mP$7qR!4wZ8vN@5bT*3cL&6yH+1fG",
        cookie_secure=True,
        enforce_csrf_header=True,
        storage_backend="s3",
        s3_access_key="prod-access-key",
        s3_secret_key="prod-strong-s3-secret-99887766",
        database_url="postgresql+psycopg://vlsi:StrongDbPass99@db.internal:5432/vlsi",
        redis_url="redis://:StrongRedisPass99@redis.internal:6379/0",
        celery_broker_url="redis://:StrongRedisPass99@redis.internal:6379/0",
        celery_result_backend="redis://:StrongRedisPass99@redis.internal:6379/1",
        celery_task_always_eager=False,
        event_bus_backend="redis",
        reference_execution_mode="docker",
        worker_bootstrap_token="prod-bootstrap-token-secret-12345",
        cors_origins=["https://studio.example.com"],
        trusted_hosts=["studio.example.com"],
    )
    valid_prod.validate_production_safety()

    bad_overrides: list[dict[str, Any]] = [
        {"jwt_secret_key": "replace-with-at-least-32-byte-random-secret"},
        {"jwt_secret_key": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"},
        {"celery_task_always_eager": True},
        {"event_bus_backend": "memory"},
        {"reference_execution_mode": "restricted_local"},
        {"s3_access_key": "minioadmin"},
        {"redis_url": "redis://localhost:6379/0"},
        {"celery_broker_url": "redis://:vlsi_redis_dev_password@redis:6379/0"},
        {"cors_origins": ["*"]},
        {"trusted_hosts": ["*"]},
    ]
    for override in bad_overrides:
        with pytest.raises(RuntimeError):
            Settings(**{**valid_prod.model_dump(), **override}).validate_production_safety()

    # In production mode, OpenAPI docs are disabled (404) and X-Worker-Token is not in CORS.
    with monkeypatch.context() as mp:
        for key, val in {
            "VLSI_ENV": "production",
            "VLSI_DEBUG": "false",
            "VLSI_JWT_SECRET_KEY": valid_prod.jwt_secret_key,
            "VLSI_COOKIE_SECURE": "true",
            "VLSI_ENFORCE_CSRF_HEADER": "true",
            "VLSI_STORAGE_BACKEND": "s3",
            "VLSI_S3_ACCESS_KEY": valid_prod.s3_access_key,
            "VLSI_S3_SECRET_KEY": valid_prod.s3_secret_key,
            "VLSI_DATABASE_URL": valid_prod.database_url,
            "VLSI_REDIS_URL": valid_prod.redis_url,
            "VLSI_CELERY_BROKER_URL": valid_prod.celery_broker_url,
            "VLSI_CELERY_RESULT_BACKEND": valid_prod.celery_result_backend,
            "VLSI_CELERY_TASK_ALWAYS_EAGER": "false",
            "VLSI_EVENT_BUS_BACKEND": "redis",
            "VLSI_REFERENCE_EXECUTION_MODE": "docker",
            "VLSI_WORKER_BOOTSTRAP_TOKEN": valid_prod.worker_bootstrap_token,
            "VLSI_CORS_ORIGINS": '["https://studio.example.com"]',
            "VLSI_TRUSTED_HOSTS": '["studio.example.com"]',
        }.items():
            mp.setenv(key, val)
        get_settings.cache_clear()
        try:
            prod_app = create_app()
            with TestClient(prod_app, base_url="https://studio.example.com") as pc:
                assert pc.get("/api/v1/openapi.json").status_code == 404
                assert pc.get("/api/v1/docs").status_code == 404
                assert pc.get("/api/v1/redoc").status_code == 404
                pre = pc.options(
                    "/api/v1/health",
                    headers={
                        "Origin": "https://studio.example.com",
                        "Access-Control-Request-Method": "POST",
                        "Access-Control-Request-Headers": "X-Requested-With, Content-Type",
                    },
                )
                allow_hdrs = pre.headers.get("access-control-allow-headers", "").lower()
                assert "x-worker-token" not in allow_hdrs
        finally:
            get_settings.cache_clear()
    get_settings.cache_clear()

    # In cookie-authenticated app routes, passing X-Worker-Token without
    # X-Requested-With must fail CSRF validation.
    app = isolated_env["app"]
    with TestClient(app) as client:  # type: ignore[arg-type]
        register_and_login(client, "csrf-strict@vlsi.example.com", "CSRF Tester")
        org_id = client.get("/api/v1/organizations").json()["items"][0]["id"]
        bad = client.post(
            "/api/v1/projects",
            json={"organization_id": org_id, "name": "Spoof CSRF"},
            headers={"X-Worker-Token": "spoofed-arbitrary-header"},
        )
        assert bad.status_code == 403, bad.text
        assert bad.json()["error"]["code"] == "CSRF_CHECK_FAILED"


@pytest.mark.integration
def test_download_artifact_and_worker_download_file_guards(client: TestClient) -> None:
    """Verify tenant isolation on artifact downloads and fencing/terminal guards on worker files."""
    app = client.app
    with TestClient(app) as outsider_c:  # type: ignore[arg-type]
        org_id, project_id, rev_id = _setup_owner_org_project(
            client, email="dl-guard-owner@vlsi.example.com", visibility="PRIVATE"
        )
        up = client.post(
            f"/api/v1/revisions/{rev_id}/files",
            files={"file": ("chip.v", b"module chip; endmodule\n", "text/plain")},
            data={"relative_path": "rtl/chip.v"},
            headers=CSRF_HEADERS,
        )
        assert up.status_code == 201
        file_id = up.json()["id"]
        assert (
            client.post(f"/api/v1/revisions/{rev_id}/seal", headers=CSRF_HEADERS).status_code == 200
        )

        other_rev = client.post(
            f"/api/v1/projects/{project_id}/revisions",
            json={"label": "r2"},
            headers=CSRF_HEADERS,
        ).json()
        other_up = client.post(
            f"/api/v1/revisions/{other_rev['id']}/files",
            files={"file": ("other.v", b"module other; endmodule\n", "text/plain")},
            data={"relative_path": "rtl/other.v"},
            headers=CSRF_HEADERS,
        )
        assert other_up.status_code == 201
        other_file_id = other_up.json()["id"]

        job_res = client.post(
            "/api/v1/jobs",
            json={
                "project_id": project_id,
                "revision_id": rev_id,
                "job_type": "REFERENCE",
                "target_worker_type": "SELF_HOSTED",
            },
            headers=CSRF_HEADERS,
        )
        assert job_res.status_code == 201
        job_id = job_res.json()["id"]

        p1 = client.post(
            "/api/v1/workers/provision",
            json={"organization_id": org_id, "name": "dl-w1", "hostname": "dl1.local"},
            headers=CSRF_HEADERS,
        ).json()
        p2 = client.post(
            "/api/v1/workers/provision",
            json={"organization_id": org_id, "name": "dl-w2", "hostname": "dl2.local"},
            headers=CSRF_HEADERS,
        ).json()
        w1_h = {"X-Worker-Token": p1["worker_token"]}
        w2_h = {"X-Worker-Token": p2["worker_token"]}
        assert (
            client.post(
                "/api/v1/workers/register",
                json={"name": "dl-w1", "hostname": "dl1.local"},
                headers=w1_h,
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/api/v1/workers/register",
                json={"name": "dl-w2", "hostname": "dl2.local"},
                headers=w2_h,
            ).status_code
            == 200
        )

        claim = client.post("/api/v1/workers/jobs/claim", headers=w1_h)
        assert claim.status_code == 200
        fence = claim.json()["fencing_token"]
        fenced_w1 = {**w1_h, "X-Job-Fencing-Token": fence}

        # Missing/stale fencing token -> 409 STALE_JOB_LEASE
        assert (
            client.get(f"/api/v1/workers/jobs/{job_id}/files/{file_id}", headers=w1_h).status_code
            == 409
        )
        # Different worker -> 403 FORBIDDEN
        assert (
            client.get(
                f"/api/v1/workers/jobs/{job_id}/files/{file_id}",
                headers={**w2_h, "X-Job-Fencing-Token": fence},
            ).status_code
            == 403
        )
        # Wrong revision file -> 404 FILE_NOT_FOUND
        assert (
            client.get(
                f"/api/v1/workers/jobs/{job_id}/files/{other_file_id}", headers=fenced_w1
            ).status_code
            == 404
        )
        # Authorized active worker downloads file cleanly
        ok_dl = client.get(f"/api/v1/workers/jobs/{job_id}/files/{file_id}", headers=fenced_w1)
        assert ok_dl.status_code == 200
        assert ok_dl.content == b"module chip; endmodule\n"

        # Artifact upload with oversized content_type truncates to <= 128 chars safely
        assert (
            client.post(
                f"/api/v1/workers/jobs/{job_id}/status",
                json={"status": "RUNNING"},
                headers=fenced_w1,
            ).status_code
            == 200
        )
        long_ct = "application/x-" + ("z" * 200)
        art_res = client.post(
            f"/api/v1/workers/jobs/{job_id}/artifacts",
            files={"file": ("report.json", b'{"ok": true}', long_ct)},
            data={"artifact_type": "report"},
            headers=fenced_w1,
        )
        assert art_res.status_code == 201, art_res.text
        art = art_res.json()
        assert len(art["content_type"]) == 128

        # Complete job -> terminal guard rejects further worker file downloads with 409
        assert (
            client.post(
                f"/api/v1/workers/jobs/{job_id}/status",
                json={"status": "SUCCESS"},
                headers=fenced_w1,
            ).status_code
            == 200
        )
        assert (
            client.get(
                f"/api/v1/workers/jobs/{job_id}/files/{file_id}", headers=fenced_w1
            ).status_code
            == 409
        )

        # User download checks: outsider rejected 403, missing 404, owner 200 with SHA header
        register_and_login(outsider_c, "dl-outsider@vlsi.example.com", "DL Outsider")
        assert outsider_c.get(f"/api/v1/artifacts/{art['id']}/download").status_code == 403
        assert client.get(f"/api/v1/artifacts/{uuid.uuid4()}/download").status_code == 404
        owner_art = client.get(f"/api/v1/artifacts/{art['id']}/download")
        assert owner_art.status_code == 200
        assert owner_art.content == b'{"ok": true}'
        assert owner_art.headers.get("X-Content-SHA256") == art["sha256_hash"]


@pytest.mark.integration
def test_upload_post_commit_delete_project_does_not_500(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify [M1]: concurrent project deletion after upload commit does not raise 500."""
    from sqlalchemy.orm import Session

    _, proj_id, rev_id = _setup_owner_org_project(
        client, email="up-del-race@vlsi.example.com", auto_seal=False
    )
    orig_commit = Session.commit
    deleted_after_upload = False

    def _delete_project_immediately_after_upload_commit(self: Session) -> None:
        nonlocal deleted_after_upload
        has_pending_sf = any(isinstance(obj, SourceFile) for obj in self.new)
        orig_commit(self)
        if has_pending_sf and not deleted_after_upload:
            deleted_after_upload = True
            s2 = get_session_factory()()
            try:
                proj = s2.get(Project, uuid.UUID(proj_id))
                if proj is not None:
                    s2.delete(proj)
                    orig_commit(s2)
            finally:
                s2.close()

    monkeypatch.setattr(Session, "commit", _delete_project_immediately_after_upload_commit)
    up = client.post(
        f"/api/v1/revisions/{rev_id}/files",
        files={"file": ("race.v", b"module race; endmodule\n", "text/plain")},
        data={"relative_path": "rtl/race.v"},
        headers=CSRF_HEADERS,
    )
    assert deleted_after_upload is True
    assert up.status_code == 201, up.text
    assert up.json()["relative_path"] == "rtl/race.v"


def _login_existing(client: TestClient, email: str, password: str = "StrongPass#2026") -> None:
    res = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
        headers=CSRF_HEADERS,
    )
    assert res.status_code == 200, res.text
