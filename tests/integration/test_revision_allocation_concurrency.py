"""Integration and PostgreSQL concurrency tests for revision number allocation."""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
import uuid
from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from apps.api.tests.conftest import CSRF_HEADERS, register_and_login
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import Base, build_engine, get_session_factory, reset_db_state
from app.main import create_app
from app.models import (
    AuditLog,
    DesignRevision,
    OrganizationMember,
    Project,
    RevisionStatus,
    Role,
)
from app.routes import projects as projects_route
from app.routes import revisions as revisions_route
from app.services.storage import LocalStorageBackend, set_storage_override


def _canonical_manifest_hash(manifest: dict[str, Any]) -> str:
    canonical = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def _clone_client(
    app: Any, source: TestClient, *, raise_server_exceptions: bool = True
) -> TestClient:
    cloned = TestClient(app, raise_server_exceptions=raise_server_exceptions)
    for cookie in source.cookies.jar:
        cloned.cookies.set(
            cookie.name,
            cookie.value or "",
            domain=cookie.domain or "",
            path=cookie.path or "/",
        )
    return cloned


def _create_org_and_project(
    client: TestClient, *, name_prefix: str = "Alloc"
) -> tuple[str, str, str]:
    suffix = uuid.uuid4().hex[:10]
    user = register_and_login(client, f"alloc-{suffix}@vlsi.example.com", "Alloc Engineer")
    user_id = str(user["id"])
    orgs = client.get("/api/v1/organizations").json()["items"]
    org_id = str(orgs[0]["id"])
    project_id = _create_project(client, org_id, f"{name_prefix} {suffix}")
    return org_id, project_id, user_id


def _create_project(client: TestClient, org_id: str, name: str) -> str:
    proj = client.post(
        "/api/v1/projects",
        json={"organization_id": org_id, "name": name},
        headers=CSRF_HEADERS,
    )
    assert proj.status_code == 201, proj.text
    return str(proj.json()["id"])


def _add_org_member(org_id: str, user_id: str, role: Role) -> None:
    db = get_session_factory()()
    try:
        db.add(
            OrganizationMember(
                organization_id=uuid.UUID(org_id),
                user_id=uuid.UUID(user_id),
                role=role,
            )
        )
        db.commit()
    finally:
        db.close()


def _create_revision(
    client: TestClient,
    project_id: str,
    *,
    label: str = "rev",
    parent_revision_id: str | None = None,
    auto_seal: bool = False,
) -> Any:
    payload: dict[str, Any] = {"label": label, "auto_seal": auto_seal}
    if parent_revision_id is not None:
        payload["parent_revision_id"] = parent_revision_id
    return client.post(
        f"/api/v1/projects/{project_id}/revisions",
        json=payload,
        headers=CSRF_HEADERS,
    )


def _fetch_revisions_and_audits(
    project_id: str,
) -> tuple[list[DesignRevision], list[AuditLog]]:
    db = get_session_factory()()
    try:
        pid = uuid.UUID(project_id)
        revs = list(
            db.execute(
                select(DesignRevision)
                .where(DesignRevision.project_id == pid)
                .order_by(DesignRevision.revision_number.asc())
            )
            .scalars()
            .all()
        )
        rev_ids = {str(r.id) for r in revs}
        all_audits = list(
            db.execute(
                select(AuditLog)
                .where(AuditLog.action == "revision.create")
                .order_by(AuditLog.created_at.asc())
            )
            .scalars()
            .all()
        )
        scoped_audits = [a for a in all_audits if a.resource_id in rev_ids]
        return revs, scoped_audits
    finally:
        db.close()


def _count_revision_create_audits(org_id: str) -> int:
    db = get_session_factory()()
    try:
        rows = (
            db.execute(
                select(AuditLog.id).where(
                    AuditLog.action == "revision.create",
                    AuditLog.organization_id == uuid.UUID(org_id),
                )
            )
            .scalars()
            .all()
        )
        return len(rows)
    finally:
        db.close()


def _assert_sealed_empty_manifest(
    rev_json: dict[str, Any], project_id: str, expected_number: int
) -> None:
    assert rev_json["status"] == RevisionStatus.SEALED.value
    assert rev_json["revision_number"] == expected_number
    assert rev_json["sealed_at"] is not None
    manifest = rev_json["manifest_json"]
    assert isinstance(manifest, dict)
    assert rev_json["manifest_hash"] == _canonical_manifest_hash(manifest)
    assert manifest["project_id"] == project_id
    assert manifest["revision_id"] == rev_json["id"]
    assert manifest["revision_number"] == expected_number
    assert manifest["file_count"] == 0
    assert manifest["total_bytes"] == 0
    assert manifest["files"] == []

    db = get_session_factory()()
    try:
        rev = db.get(DesignRevision, uuid.UUID(rev_json["id"]))
        assert rev is not None
        assert rev.status == RevisionStatus.SEALED
        assert rev.revision_number == expected_number
        assert rev.manifest_hash == _canonical_manifest_hash(rev.manifest_json)
        assert rev.manifest_json == manifest
    finally:
        db.close()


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


@pytest.fixture()
def pg_env(tmp_path: Path) -> Generator[dict[str, Any], None, None]:
    pg_url = os.environ.get("VLSI_TEST_POSTGRES_URL")
    if not pg_url:
        pytest.skip("VLSI_TEST_POSTGRES_URL not set")

    schema = f"rev_alloc_{uuid.uuid4().hex[:12]}"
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
        search_opt = f"-csearch_path={schema}"
        merged_opts = f"{existing_opts} {search_opt}".strip()
        scoped_url = url.update_query_dict({"options": merged_opts}).render_as_string(
            hide_password=False
        )

        os.environ["VLSI_DATABASE_URL"] = scoped_url
        get_settings.cache_clear()

        engine = build_engine(scoped_url)
        storage = LocalStorageBackend(tmp_path / "pg_storage")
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


@pytest.mark.postgres
def test_pg_concurrent_two_revisions_same_project_barrier(pg_env: dict[str, Any]) -> None:
    app = pg_env["app"]

    with TestClient(app) as client:
        org_id, project_id, _ = _create_org_and_project(client, name_prefix="Barrier")
        barrier = threading.Barrier(2)

        def worker(idx: int) -> tuple[int, dict[str, Any]]:
            with _clone_client(app, client) as c:
                barrier.wait(timeout=10)
                res = _create_revision(c, project_id, label=f"concurrent-{idx}")
                return res.status_code, res.json()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(worker, range(2)))

        for status_code, body in results:
            assert status_code == 201, body

        numbers = sorted(int(body["revision_number"]) for _, body in results)
        assert numbers == [1, 2], results

        revs, audits = _fetch_revisions_and_audits(project_id)
        assert [r.revision_number for r in revs] == [1, 2]
        assert len(audits) == 2
        assert _count_revision_create_audits(org_id) == 2


@pytest.mark.postgres
def test_pg_create_revision_blocks_on_project_for_update_lock(
    pg_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    app = pg_env["app"]
    engine = pg_env["engine"]

    with TestClient(app) as client:
        org_id, project_id, _ = _create_org_and_project(client, name_prefix="LockWait")
        rev1_locked = threading.Event()
        release_rev1 = threading.Event()
        paused_once = False
        pause_guard = threading.Lock()
        orig_audit = revisions_route.record_audit_log

        def paused_audit(db: Session, **kwargs: Any) -> Any:
            nonlocal paused_once
            if kwargs.get("action") == "revision.create":
                should_pause = False
                with pause_guard:
                    if not paused_once:
                        paused_once = True
                        should_pause = True
                if should_pause:
                    rev1_locked.set()
                    assert release_rev1.wait(timeout=10)
            return orig_audit(db, **kwargs)

        monkeypatch.setattr(revisions_route, "record_audit_log", paused_audit)

        def run_create(label: str) -> Any:
            with _clone_client(app, client) as c:
                return _create_revision(c, project_id, label=label)

        with ThreadPoolExecutor(max_workers=2) as pool:
            first_future = pool.submit(run_create, "first")
            try:
                assert rev1_locked.wait(timeout=5)
                second_future = pool.submit(run_create, "second")

                ok, snap = _wait_for_pg_relation_lock_waiter(engine, "projects", timeout=3.0)
                assert ok, f"second_done={second_future.done()} pg={snap}"
                assert not second_future.done()
            finally:
                release_rev1.set()
            first_res = first_future.result(timeout=10)
            second_res = second_future.result(timeout=10)

        assert first_res.status_code == 201, first_res.text
        assert second_res.status_code == 201, second_res.text
        assert first_res.json()["revision_number"] == 1
        assert second_res.json()["revision_number"] == 2

        revs, audits = _fetch_revisions_and_audits(project_id)
        assert [r.revision_number for r in revs] == [1, 2]
        assert len(audits) == 2
        assert _count_revision_create_audits(org_id) == 2


@pytest.mark.postgres
def test_pg_concurrent_auto_seal_two_engineers_sequential_manifests(
    pg_env: dict[str, Any],
) -> None:
    app = pg_env["app"]

    with TestClient(app) as eng1_client, TestClient(app) as eng2_client:
        org_id, project_id, _ = _create_org_and_project(eng1_client, name_prefix="AutoSeal")
        suffix = uuid.uuid4().hex[:10]
        eng2_user = register_and_login(
            eng2_client, f"eng2-{suffix}@vlsi.example.com", "Second Engineer"
        )
        _add_org_member(org_id, str(eng2_user["id"]), Role.ENGINEER)

        barrier = threading.Barrier(2)

        def worker(source: TestClient, label: str) -> tuple[int, dict[str, Any]]:
            with _clone_client(app, source) as c:
                barrier.wait(timeout=10)
                res = _create_revision(c, project_id, label=label, auto_seal=True)
                return res.status_code, res.json()

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(worker, eng1_client, "eng1-sealed")
            f2 = pool.submit(worker, eng2_client, "eng2-sealed")
            results = [f1.result(timeout=15), f2.result(timeout=15)]

        for status_code, body in results:
            assert status_code == 201, body

        bodies_by_num = {int(body["revision_number"]): body for _, body in results}
        assert sorted(bodies_by_num.keys()) == [1, 2]
        _assert_sealed_empty_manifest(bodies_by_num[1], project_id, 1)
        _assert_sealed_empty_manifest(bodies_by_num[2], project_id, 2)

        revs, audits = _fetch_revisions_and_audits(project_id)
        assert [r.revision_number for r in revs] == [1, 2]
        assert len(audits) == 2


@pytest.mark.postgres
def test_pg_create_revision_separate_project_does_not_block(pg_env: dict[str, Any]) -> None:
    app = pg_env["app"]
    engine = pg_env["engine"]

    with TestClient(app) as client:
        org_id, project_a_id, _ = _create_org_and_project(client, name_prefix="ProjA")
        project_b_id = _create_project(client, org_id, f"ProjB {uuid.uuid4().hex[:8]}")

        with engine.connect() as conn_a:
            trans_a = conn_a.begin()
            try:
                locked = conn_a.execute(
                    select(Project).where(Project.id == uuid.UUID(project_a_id)).with_for_update()
                ).scalar_one_or_none()
                assert locked is not None

                def create_on_b() -> tuple[float, Any]:
                    with _clone_client(app, client) as c:
                        started = time.monotonic()
                        res = _create_revision(c, project_b_id, label="proj-b-rev-1")
                        return time.monotonic() - started, res

                with ThreadPoolExecutor(max_workers=1) as pool:
                    elapsed, res_b = pool.submit(create_on_b).result(timeout=5.0)

                assert elapsed < 2.5, f"Project B unexpectedly waited ({elapsed:.2f}s)"
                assert res_b.status_code == 201, res_b.text
                assert res_b.json()["revision_number"] == 1
            finally:
                trans_a.rollback()

        revs_a, audits_a = _fetch_revisions_and_audits(project_a_id)
        revs_b, audits_b = _fetch_revisions_and_audits(project_b_id)
        assert revs_a == []
        assert audits_a == []
        assert [r.revision_number for r in revs_b] == [1]
        assert len(audits_b) == 1


def _assert_failed_creation_preserves_sequence(
    app: Any, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    org_id, project_id, _ = _create_org_and_project(client, name_prefix="Rollback")

    first = _create_revision(client, project_id, label="rev-1")
    assert first.status_code == 201, first.text
    assert first.json()["revision_number"] == 1

    # Failure 1: invalid parent_revision_id -> 400
    bad_parent = _create_revision(
        client, project_id, label="bad-parent", parent_revision_id=str(uuid.uuid4())
    )
    assert bad_parent.status_code == 400, bad_parent.text
    assert bad_parent.json()["error"]["code"] == "INVALID_PARENT_REVISION"

    # Failure 2: simulated error after db.flush() during audit log write -> 500
    orig_audit = revisions_route.record_audit_log

    def fail_audit(db: Session, **kwargs: Any) -> Any:
        if kwargs.get("action") == "revision.create":
            raise RuntimeError("simulated audit failure after flush")
        return orig_audit(db, **kwargs)

    monkeypatch.setattr(revisions_route, "record_audit_log", fail_audit)
    audit_fail_res = _create_revision(client, project_id, label="audit-fail")
    assert audit_fail_res.status_code == 500
    monkeypatch.setattr(revisions_route, "record_audit_log", orig_audit)

    # Failure 3: simulated error at db.commit() after flush and audit staging -> 500
    original_commit = Session.commit
    fail_commit_active = True

    def fail_revision_commit(self: Session) -> None:
        if fail_commit_active and any(
            isinstance(obj, DesignRevision) for obj in self.identity_map.values()
        ):
            raise RuntimeError("simulated database commit failure")
        original_commit(self)

    monkeypatch.setattr(Session, "commit", fail_revision_commit)
    try:
        commit_fail_res = _create_revision(client, project_id, label="commit-fail")
    finally:
        fail_commit_active = False
        monkeypatch.setattr(Session, "commit", original_commit)
    assert commit_fail_res.status_code == 500

    revs_mid, audits_mid = _fetch_revisions_and_audits(project_id)
    assert [r.revision_number for r in revs_mid] == [1]
    assert len(audits_mid) == 1
    assert _count_revision_create_audits(org_id) == 1

    # Next revision must receive sequential number 2
    second = _create_revision(client, project_id, label="rev-2")
    assert second.status_code == 201, second.text
    assert second.json()["revision_number"] == 2

    revs_after, audits_after = _fetch_revisions_and_audits(project_id)
    assert [r.revision_number for r in revs_after] == [1, 2]
    assert len(audits_after) == 2
    assert [a.details_json["revision_number"] for a in audits_after] == [1, 2]
    assert _count_revision_create_audits(org_id) == 2


@pytest.mark.integration
def test_sqlite_failed_creation_does_not_corrupt_sequence(
    isolated_env: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    app = isolated_env["app"]
    with TestClient(app, raise_server_exceptions=False) as client:  # type: ignore[arg-type]
        _assert_failed_creation_preserves_sequence(app, client, monkeypatch)


@pytest.mark.postgres
def test_pg_failed_creation_does_not_corrupt_sequence(
    pg_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    app = pg_env["app"]
    with TestClient(app, raise_server_exceptions=False) as client:
        _assert_failed_creation_preserves_sequence(app, client, monkeypatch)


@pytest.mark.integration
@pytest.mark.parametrize(
    ("orig", "expected"),
    [
        (
            SimpleNamespace(
                sqlstate="23505",
                diag=SimpleNamespace(constraint_name="uq_revision_project_number"),
            ),
            True,
        ),
        (
            SimpleNamespace(
                pgcode="23505",
                diag=SimpleNamespace(constraint_name="uq_revision_project_number"),
            ),
            True,
        ),
        (
            SimpleNamespace(
                sqlstate="23505",
                diag=SimpleNamespace(constraint_name="uq_project_org_slug"),
            ),
            False,
        ),
        (
            SimpleNamespace(
                sqlstate="23503",
                diag=SimpleNamespace(constraint_name="uq_revision_project_number"),
            ),
            False,
        ),
        (
            Exception(
                "UNIQUE constraint failed: design_revisions.project_id, "
                "design_revisions.revision_number"
            ),
            True,
        ),
        (
            Exception("UNIQUE constraint failed: source_files.revision_id, source_files.path"),
            False,
        ),
        (Exception("FOREIGN KEY constraint failed"), False),
    ],
)
def test_is_revision_number_conflict_classification(orig: Any, expected: bool) -> None:
    exc = IntegrityError("INSERT INTO design_revisions ...", {}, orig)
    assert revisions_route._is_revision_number_conflict(exc) is expected


@pytest.mark.integration
def test_sqlite_conflict_retry_recovers_on_attempt_2(
    isolated_env: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    app = isolated_env["app"]
    with TestClient(app) as client:  # type: ignore[arg-type]
        org_id, project_id, user_id = _create_org_and_project(client, name_prefix="Retry")

        original_commit = Session.commit
        original_rollback = Session.rollback
        attempts = 0
        inject_conflict = True
        insert_winner_on_rollback = False

        def commit_with_first_conflict(self: Session) -> None:
            nonlocal attempts, insert_winner_on_rollback
            if inject_conflict and any(
                isinstance(obj, DesignRevision) for obj in self.identity_map.values()
            ):
                attempts += 1
                if attempts == 1:
                    insert_winner_on_rollback = True
                    raise IntegrityError(
                        "INSERT INTO design_revisions ...",
                        {},
                        Exception(
                            "UNIQUE constraint failed: design_revisions.project_id, "
                            "design_revisions.revision_number"
                        ),
                    )
            original_commit(self)

        def rollback_and_seed_winner(self: Session) -> None:
            nonlocal insert_winner_on_rollback
            original_rollback(self)
            if insert_winner_on_rollback:
                insert_winner_on_rollback = False
                # Simulate the winning concurrent request committing revision 1
                winner_db = get_session_factory()()
                try:
                    winner_db.add(
                        DesignRevision(
                            project_id=uuid.UUID(project_id),
                            revision_number=1,
                            label="winner-rev-1",
                            status=RevisionStatus.OPEN,
                            created_by=uuid.UUID(user_id),
                        )
                    )
                    original_commit(winner_db)
                finally:
                    winner_db.close()

        monkeypatch.setattr(Session, "commit", commit_with_first_conflict)
        monkeypatch.setattr(Session, "rollback", rollback_and_seed_winner)
        try:
            res = _create_revision(client, project_id, label="retried-rev")
        finally:
            inject_conflict = False
            monkeypatch.setattr(Session, "commit", original_commit)
            monkeypatch.setattr(Session, "rollback", original_rollback)

        assert res.status_code == 201, res.text
        assert attempts == 2
        assert res.json()["revision_number"] == 2

        revs, audits = _fetch_revisions_and_audits(project_id)
        assert [r.revision_number for r in revs] == [1, 2]
        assert [r.label for r in revs] == ["winner-rev-1", "retried-rev"]
        assert len(audits) == 1
        assert audits[0].details_json["revision_number"] == 2
        assert _count_revision_create_audits(org_id) == 1


@pytest.mark.integration
def test_sqlite_conflict_retry_exhausted_returns_409(
    isolated_env: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    app = isolated_env["app"]
    with TestClient(app) as client:  # type: ignore[arg-type]
        org_id, project_id, _ = _create_org_and_project(client, name_prefix="Exhaust")

        original_commit = Session.commit
        attempts = 0
        inject_conflict = True

        def always_conflict(self: Session) -> None:
            nonlocal attempts
            if inject_conflict and any(
                isinstance(obj, DesignRevision) for obj in self.identity_map.values()
            ):
                attempts += 1
                raise IntegrityError(
                    "INSERT INTO design_revisions ...",
                    {},
                    Exception(
                        "UNIQUE constraint failed: design_revisions.project_id, "
                        "design_revisions.revision_number"
                    ),
                )
            original_commit(self)

        monkeypatch.setattr(Session, "commit", always_conflict)
        try:
            res = _create_revision(client, project_id, label="always-conflicts")
        finally:
            inject_conflict = False
            monkeypatch.setattr(Session, "commit", original_commit)

        assert res.status_code == 409, res.text
        assert res.json()["error"]["code"] == "REVISION_NUMBER_CONFLICT"
        assert attempts == 3

        revs, audits = _fetch_revisions_and_audits(project_id)
        assert revs == []
        assert audits == []
        assert _count_revision_create_audits(org_id) == 0


@pytest.mark.integration
@pytest.mark.parametrize(
    "error_message",
    [
        "FOREIGN KEY constraint failed",
        "UNIQUE constraint failed: projects.organization_id, projects.slug",
    ],
)
def test_sqlite_unrelated_integrity_error_not_retried_or_masked(
    isolated_env: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
    error_message: str,
) -> None:
    app = isolated_env["app"]
    with TestClient(app, raise_server_exceptions=False) as client:  # type: ignore[arg-type]
        org_id, project_id, _ = _create_org_and_project(client, name_prefix="Unrelated")

        original_commit = Session.commit
        attempts = 0
        inject_error = True

        def raise_unrelated(self: Session) -> None:
            nonlocal attempts
            if inject_error and any(
                isinstance(obj, DesignRevision) for obj in self.identity_map.values()
            ):
                attempts += 1
                raise IntegrityError(
                    "INSERT INTO design_revisions ...",
                    {},
                    Exception(error_message),
                )
            original_commit(self)

        monkeypatch.setattr(Session, "commit", raise_unrelated)
        try:
            res = _create_revision(client, project_id, label="unrelated-err")
        finally:
            inject_error = False
            monkeypatch.setattr(Session, "commit", original_commit)

        assert attempts == 1
        assert res.status_code == 500
        assert "REVISION_NUMBER_CONFLICT" not in res.text

        revs, audits = _fetch_revisions_and_audits(project_id)
        assert revs == []
        assert audits == []
        assert _count_revision_create_audits(org_id) == 0


@pytest.mark.postgres
def test_pg_raw_duplicate_unique_violation_and_classifier(pg_env: dict[str, Any]) -> None:
    import psycopg

    app = pg_env["app"]
    engine = pg_env["engine"]

    with TestClient(app) as client:
        org_id, project_id, user_id = _create_org_and_project(client, name_prefix="RawUQ")
        first = _create_revision(client, project_id, label="rev-1")
        assert first.status_code == 201, first.text

        with engine.connect() as conn:
            with pytest.raises(IntegrityError) as rev_exc_info:
                conn.execute(
                    text(
                        "INSERT INTO design_revisions "
                        "(id, project_id, revision_number, label, status, manifest_json, "
                        "created_by, created_at) "
                        "VALUES (:id, :pid, 1, 'dup-rev', 'OPEN', '{}'::jsonb, :uid, now())"
                    ),
                    {
                        "id": uuid.uuid4(),
                        "pid": uuid.UUID(project_id),
                        "uid": uuid.UUID(user_id),
                    },
                )
            conn.rollback()

        orig = rev_exc_info.value.orig
        assert isinstance(orig, psycopg.errors.UniqueViolation)
        assert orig.sqlstate == "23505"
        assert orig.diag.constraint_name == "uq_revision_project_number"
        assert revisions_route._is_revision_number_conflict(rev_exc_info.value) is True

        # Unrelated PG UniqueViolation must NOT be classified as revision conflict
        with engine.connect() as conn:
            existing_slug = conn.execute(
                select(Project.slug).where(Project.id == uuid.UUID(project_id))
            ).scalar_one()
            with pytest.raises(IntegrityError) as proj_exc_info:
                conn.execute(
                    text(
                        "INSERT INTO projects "
                        "(id, organization_id, name, slug, visibility, settings_json, "
                        "created_by, created_at, updated_at) "
                        "VALUES (:id, :oid, 'Dup', :slug, 'ORGANIZATION', '{}'::jsonb, "
                        ":uid, now(), now())"
                    ),
                    {
                        "id": uuid.uuid4(),
                        "oid": uuid.UUID(org_id),
                        "slug": existing_slug,
                        "uid": uuid.UUID(user_id),
                    },
                )
            conn.rollback()

        other_orig = proj_exc_info.value.orig
        assert isinstance(other_orig, psycopg.errors.UniqueViolation)
        assert other_orig.sqlstate == "23505"
        assert other_orig.diag.constraint_name == "uq_project_org_slug"
        assert revisions_route._is_revision_number_conflict(proj_exc_info.value) is False


@pytest.mark.integration
def test_create_revision_rbac_tenant_isolation_and_cross_project_parent(
    isolated_env: dict[str, object],
) -> None:
    app = isolated_env["app"]

    with (
        TestClient(app) as org_a_client,  # type: ignore[arg-type]
        TestClient(app) as org_b_client,  # type: ignore[arg-type]
        TestClient(app) as viewer_client,  # type: ignore[arg-type]
    ):
        org_a_id, proj_a_id, _ = _create_org_and_project(org_a_client, name_prefix="OrgA")
        _, proj_b_id, _ = _create_org_and_project(org_b_client, name_prefix="OrgB")
        viewer_user = register_and_login(
            viewer_client, f"viewer-{uuid.uuid4().hex[:8]}@vlsi.example.com", "Viewer User"
        )
        _add_org_member(org_a_id, str(viewer_user["id"]), Role.VIEWER)

        rev_a1 = _create_revision(org_a_client, proj_a_id, label="a1")
        rev_b1 = _create_revision(org_b_client, proj_b_id, label="b1")
        assert rev_a1.status_code == 201, rev_a1.text
        assert rev_b1.status_code == 201, rev_b1.text

        # Org B user cannot create revision in Org A project
        cross_tenant = _create_revision(org_b_client, proj_a_id, label="intruder")
        assert cross_tenant.status_code == 403, cross_tenant.text
        assert cross_tenant.json()["error"]["code"] == "FORBIDDEN"

        # Org A VIEWER cannot create revision in Org A project
        viewer_attempt = _create_revision(viewer_client, proj_a_id, label="viewer-denied")
        assert viewer_attempt.status_code == 403, viewer_attempt.text
        assert viewer_attempt.json()["error"]["code"] == "FORBIDDEN"

        # Cross-project parent_revision_id must be rejected
        cross_parent = _create_revision(
            org_a_client,
            proj_a_id,
            label="cross-parent",
            parent_revision_id=rev_b1.json()["id"],
        )
        assert cross_parent.status_code == 400, cross_parent.text
        assert cross_parent.json()["error"]["code"] == "INVALID_PARENT_REVISION"

        # Nonexistent project returns 404
        missing_proj = _create_revision(org_a_client, str(uuid.uuid4()), label="missing")
        assert missing_proj.status_code == 404, missing_proj.text
        assert missing_proj.json()["error"]["code"] == "PROJECT_NOT_FOUND"

        revs_a, audits_a = _fetch_revisions_and_audits(proj_a_id)
        revs_b, audits_b = _fetch_revisions_and_audits(proj_b_id)
        assert [r.revision_number for r in revs_a] == [1]
        assert [r.revision_number for r in revs_b] == [1]
        assert len(audits_a) == 1
        assert len(audits_b) == 1


@pytest.mark.postgres
def test_pg_create_revision_vs_delete_project_delete_wins_404(
    pg_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    app = pg_env["app"]
    engine = pg_env["engine"]

    with TestClient(app) as client:
        org_id, project_id, _ = _create_org_and_project(client, name_prefix="DelRace")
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

        def run_create() -> Any:
            with _clone_client(app, client) as c:
                return _create_revision(c, project_id, label="raced-after-delete")

        with ThreadPoolExecutor(max_workers=2) as pool:
            delete_future = pool.submit(run_delete)
            try:
                assert delete_locked.wait(timeout=5)
                create_future = pool.submit(run_create)

                ok, snap = _wait_for_pg_relation_lock_waiter(engine, "projects", timeout=3.0)
                assert ok, f"create_done={create_future.done()} pg={snap}"
                assert not create_future.done()
            finally:
                release_delete.set()
            delete_res = delete_future.result(timeout=10)
            create_res = create_future.result(timeout=10)

        assert delete_res.status_code == 204, delete_res.text
        assert create_res.status_code == 404, create_res.text
        assert create_res.json()["error"]["code"] == "PROJECT_NOT_FOUND"

        revs, audits = _fetch_revisions_and_audits(project_id)
        assert revs == []
        assert audits == []
        assert _count_revision_create_audits(org_id) == 0


@pytest.mark.postgres
def test_pg_create_revision_auto_seal_vs_delete_project_returns_409(
    pg_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    app = pg_env["app"]
    engine = pg_env["engine"]

    with TestClient(app) as client:
        _, project_id, _ = _create_org_and_project(client, name_prefix="SealDelRace")
        create_locked = threading.Event()
        release_create = threading.Event()
        orig_audit = revisions_route.record_audit_log

        def paused_create_audit(db: Session, **kwargs: Any) -> Any:
            if kwargs.get("action") == "revision.create":
                create_locked.set()
                assert release_create.wait(timeout=10)
            return orig_audit(db, **kwargs)

        monkeypatch.setattr(revisions_route, "record_audit_log", paused_create_audit)

        def run_create() -> Any:
            with _clone_client(app, client) as c:
                return _create_revision(c, project_id, label="sealed-winner", auto_seal=True)

        def run_delete() -> Any:
            with _clone_client(app, client) as c:
                return c.delete(f"/api/v1/projects/{project_id}", headers=CSRF_HEADERS)

        with ThreadPoolExecutor(max_workers=2) as pool:
            create_future = pool.submit(run_create)
            try:
                assert create_locked.wait(timeout=5)
                delete_future = pool.submit(run_delete)

                ok, snap = _wait_for_pg_relation_lock_waiter(engine, "projects", timeout=3.0)
                assert ok, f"delete_done={delete_future.done()} pg={snap}"
                assert not delete_future.done()
            finally:
                release_create.set()
            create_res = create_future.result(timeout=10)
            delete_res = delete_future.result(timeout=10)

        assert create_res.status_code == 201, create_res.text
        assert delete_res.status_code == 409, delete_res.text
        assert delete_res.json()["error"]["code"] == "PROJECT_HAS_IMMUTABLE_HISTORY"
        _assert_sealed_empty_manifest(create_res.json(), project_id, 1)


@pytest.mark.integration
def test_sqlite_concurrent_create_revisions_safe(isolated_env: dict[str, object]) -> None:
    app = isolated_env["app"]

    with TestClient(app, raise_server_exceptions=False) as client:  # type: ignore[arg-type]
        org_id, project_id, _ = _create_org_and_project(client, name_prefix="SqliteRace")
        barrier = threading.Barrier(2)

        def worker(idx: int) -> tuple[int, dict[str, Any]]:
            with _clone_client(app, client, raise_server_exceptions=False) as c:
                barrier.wait(timeout=10)
                res = _create_revision(c, project_id, label=f"sqlite-concurrent-{idx}")
                body: dict[str, Any] = (
                    res.json()
                    if "application/json" in res.headers.get("content-type", "")
                    else {"text": res.text}
                )
                return res.status_code, body

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(worker, range(2)))

        created_numbers = [
            int(body["revision_number"]) for status_code, body in results if status_code == 201
        ]
        assert len(created_numbers) >= 1, results
        assert len(created_numbers) == len(set(created_numbers)), results
        assert sorted(created_numbers) == list(range(1, len(created_numbers) + 1)), results
        for status_code, body in results:
            assert status_code in (201, 409), f"Unexpected status={status_code} body={body}"
            if status_code == 409:
                assert body["error"]["code"] == "REVISION_NUMBER_CONFLICT"

        revs, audits = _fetch_revisions_and_audits(project_id)
        assert [r.revision_number for r in revs] == sorted(created_numbers)
        assert len(audits) == len(created_numbers)
        assert _count_revision_create_audits(org_id) == len(created_numbers)
