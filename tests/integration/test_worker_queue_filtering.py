"""Regression tests for SQL-side worker candidate filtering in claim_next_job."""

from __future__ import annotations

import os
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.database import Base, build_engine, get_session_factory
from app.models import (
    DesignRevision,
    EdaJob,
    JobStatus,
    JobType,
    Organization,
    OrganizationMember,
    Project,
    RevisionStatus,
    Role,
    User,
    Worker,
    WorkerStatus,
    WorkerType,
)
from app.services.job_service import claim_next_job


def _seed_org_context(db: Session, tag: str) -> tuple[User, Organization, Project, DesignRevision]:
    suffix = f"{tag}-{uuid.uuid4().hex[:8]}"
    user = User(
        email=f"{suffix}@vlsi.example.com",
        full_name=f"User {tag}",
        password_hash="not-used-in-service-test",
    )
    db.add(user)
    db.flush()

    org = Organization(name=f"Org {suffix}", slug=f"org-{suffix}", created_by=user.id)
    db.add(org)
    db.flush()
    db.add(OrganizationMember(organization_id=org.id, user_id=user.id, role=Role.OWNER))

    project = Project(
        organization_id=org.id,
        name=f"Chip {suffix}",
        slug=f"chip-{suffix}",
        created_by=user.id,
    )
    db.add(project)
    db.flush()

    revision = DesignRevision(
        project_id=project.id,
        revision_number=1,
        label="r1",
        status=RevisionStatus.SEALED,
        manifest_hash="0" * 64,
        manifest_json={"files": []},
        created_by=user.id,
    )
    db.add(revision)
    db.flush()
    return user, org, project, revision


def _create_worker(
    db: Session,
    *,
    worker_type: WorkerType,
    organization_id: uuid.UUID | None,
    name: str,
) -> Worker:
    worker = Worker(
        organization_id=organization_id,
        name=name,
        hostname=f"{name}.local",
        worker_type=worker_type,
        status=WorkerStatus.ONLINE,
        api_key_hash=uuid.uuid4().hex + uuid.uuid4().hex,
    )
    db.add(worker)
    db.flush()
    return worker


def _create_job(
    db: Session,
    *,
    org: Organization,
    project: Project,
    revision: DesignRevision,
    user: User,
    queued_at: datetime,
    payload_json: dict[str, Any],
    worker_id: uuid.UUID | None = None,
    job_id: uuid.UUID | None = None,
) -> EdaJob:
    job = EdaJob(
        id=job_id or uuid.uuid4(),
        organization_id=org.id,
        project_id=project.id,
        revision_id=revision.id,
        submitted_by=user.id,
        worker_id=worker_id,
        job_type=JobType.REFERENCE,
        status=JobStatus.QUEUED,
        payload_json=payload_json,
        config_json={"task_name": "manifest_digest"},
        queued_at=queued_at,
    )
    db.add(job)
    db.flush()
    return job


def _assert_all_queued_unowned(db: Session, job_ids: list[uuid.UUID]) -> None:
    rows = db.execute(select(EdaJob).where(EdaJob.id.in_(job_ids))).scalars().all()
    assert len(rows) == len(job_ids)
    for row in rows:
        assert row.status == JobStatus.QUEUED
        assert row.worker_id is None


@pytest.mark.integration
@pytest.mark.parametrize("worker_type", [WorkerType.CLOUD, WorkerType.SELF_HOSTED])
def test_empty_queue_returns_none_for_all_worker_types(
    isolated_env: dict[str, object],
    worker_type: WorkerType,
) -> None:
    db = get_session_factory()()
    try:
        org_id: uuid.UUID | None = None
        if worker_type == WorkerType.SELF_HOSTED:
            _, org, _, _ = _seed_org_context(db, "empty-queue")
            org_id = org.id
        worker = _create_worker(
            db,
            worker_type=worker_type,
            organization_id=org_id,
            name=f"empty-{worker_type.value.lower()}",
        )
        db.commit()

        assert db.execute(select(EdaJob)).scalars().all() == []
        assert claim_next_job(db, worker) is None
    finally:
        db.close()


@pytest.mark.integration
def test_self_hosted_worker_not_starved_by_25_older_cloud_jobs(
    isolated_env: dict[str, object],
) -> None:
    base_time = datetime(2026, 1, 1, tzinfo=UTC)
    db = get_session_factory()()
    try:
        user, org, project, revision = _seed_org_context(db, "sh-filter")
        worker = _create_worker(
            db, worker_type=WorkerType.SELF_HOSTED, organization_id=org.id, name="sh-1"
        )
        cloud_ids = [
            _create_job(
                db,
                org=org,
                project=project,
                revision=revision,
                user=user,
                queued_at=base_time + timedelta(seconds=i),
                payload_json={"target_worker_type": WorkerType.CLOUD.value},
            ).id
            for i in range(25)
        ]
        target = _create_job(
            db,
            org=org,
            project=project,
            revision=revision,
            user=user,
            queued_at=base_time + timedelta(seconds=100),
            payload_json={"target_worker_type": WorkerType.SELF_HOSTED.value},
        )
        db.commit()

        claimed = claim_next_job(db, worker)
        db.commit()

        assert claimed is not None
        assert claimed.id == target.id
        assert claimed.status == JobStatus.CLAIMED
        assert claimed.worker_id == worker.id

        assert claim_next_job(db, worker) is None
        _assert_all_queued_unowned(db, cloud_ids)
    finally:
        db.close()


@pytest.mark.integration
def test_cloud_worker_not_starved_by_25_older_self_hosted_jobs(
    isolated_env: dict[str, object],
) -> None:
    base_time = datetime(2026, 1, 1, tzinfo=UTC)
    db = get_session_factory()()
    try:
        user, org, project, revision = _seed_org_context(db, "cloud-filter")
        cloud_worker = _create_worker(
            db, worker_type=WorkerType.CLOUD, organization_id=None, name="cloud-1"
        )
        sh_ids = [
            _create_job(
                db,
                org=org,
                project=project,
                revision=revision,
                user=user,
                queued_at=base_time + timedelta(seconds=i),
                payload_json={"target_worker_type": WorkerType.SELF_HOSTED.value},
            ).id
            for i in range(25)
        ]
        target = _create_job(
            db,
            org=org,
            project=project,
            revision=revision,
            user=user,
            queued_at=base_time + timedelta(seconds=100),
            payload_json={"target_worker_type": WorkerType.CLOUD.value},
        )
        db.commit()

        claimed = claim_next_job(db, cloud_worker)
        db.commit()

        assert claimed is not None
        assert claimed.id == target.id
        assert claimed.status == JobStatus.CLAIMED
        assert claimed.worker_id == cloud_worker.id

        assert claim_next_job(db, cloud_worker) is None
        _assert_all_queued_unowned(db, sh_ids)
    finally:
        db.close()


@pytest.mark.integration
@pytest.mark.parametrize("worker_type", [WorkerType.CLOUD, WorkerType.SELF_HOSTED])
def test_unpinned_jobs_eligible_behind_25_ineligible_jobs(
    isolated_env: dict[str, object],
    worker_type: WorkerType,
) -> None:
    opposite_type = WorkerType.SELF_HOSTED if worker_type == WorkerType.CLOUD else WorkerType.CLOUD
    base_time = datetime(2026, 1, 1, tzinfo=UTC)
    db = get_session_factory()()
    try:
        user, org, project, revision = _seed_org_context(db, f"unpinned-{worker_type.value}")
        worker = _create_worker(
            db,
            worker_type=worker_type,
            organization_id=org.id if worker_type == WorkerType.SELF_HOSTED else None,
            name=f"w-{worker_type.value.lower()}",
        )
        ineligible_ids = [
            _create_job(
                db,
                org=org,
                project=project,
                revision=revision,
                user=user,
                queued_at=base_time + timedelta(seconds=i),
                payload_json={"target_worker_type": opposite_type.value},
            ).id
            for i in range(25)
        ]
        # Cover explicit JSON null, missing key, and empty string.
        unpinned_payloads: list[dict[str, Any]] = [
            {"target_worker_type": None},
            {},
            {"target_worker_type": ""},
        ]
        expected_ids = [
            _create_job(
                db,
                org=org,
                project=project,
                revision=revision,
                user=user,
                queued_at=base_time + timedelta(seconds=100 + idx),
                payload_json=payload,
            ).id
            for idx, payload in enumerate(unpinned_payloads)
        ]
        db.commit()

        claimed_ids: list[uuid.UUID] = []
        for _ in range(3):
            claimed = claim_next_job(db, worker)
            db.commit()
            assert claimed is not None
            claimed_ids.append(claimed.id)

        assert claimed_ids == expected_ids
        assert claim_next_job(db, worker) is None
        _assert_all_queued_unowned(db, ineligible_ids)
    finally:
        db.close()


@pytest.mark.integration
def test_org_isolation_prevents_cross_org_starvation(isolated_env: dict[str, object]) -> None:
    base_time = datetime(2026, 1, 1, tzinfo=UTC)
    db = get_session_factory()()
    try:
        user_a, org_a, proj_a, rev_a = _seed_org_context(db, "org-a")
        user_b, org_b, proj_b, rev_b = _seed_org_context(db, "org-b")

        worker_b = _create_worker(
            db, worker_type=WorkerType.SELF_HOSTED, organization_id=org_b.id, name="sh-org-b"
        )
        orphan_sh_worker = _create_worker(
            db, worker_type=WorkerType.SELF_HOSTED, organization_id=None, name="sh-orphan"
        )

        org_a_ids = [
            _create_job(
                db,
                org=org_a,
                project=proj_a,
                revision=rev_a,
                user=user_a,
                queued_at=base_time + timedelta(seconds=i),
                payload_json={"target_worker_type": WorkerType.SELF_HOSTED.value},
            ).id
            for i in range(25)
        ]
        org_b_job = _create_job(
            db,
            org=org_b,
            project=proj_b,
            revision=rev_b,
            user=user_b,
            queued_at=base_time + timedelta(seconds=100),
            payload_json={"target_worker_type": WorkerType.SELF_HOSTED.value},
        )
        db.commit()

        assert claim_next_job(db, orphan_sh_worker) is None

        claimed = claim_next_job(db, worker_b)
        db.commit()
        assert claimed is not None
        assert claimed.id == org_b_job.id
        assert claimed.organization_id == org_b.id

        assert claim_next_job(db, worker_b) is None
        _assert_all_queued_unowned(db, org_a_ids)
    finally:
        db.close()


@pytest.mark.integration
def test_queued_rows_with_worker_id_do_not_consume_candidate_slots(
    isolated_env: dict[str, object],
) -> None:
    base_time = datetime(2026, 1, 1, tzinfo=UTC)
    db = get_session_factory()()
    try:
        user, org, project, revision = _seed_org_context(db, "preassigned")
        other_worker = _create_worker(
            db, worker_type=WorkerType.SELF_HOSTED, organization_id=org.id, name="sh-other"
        )
        worker = _create_worker(
            db, worker_type=WorkerType.SELF_HOSTED, organization_id=org.id, name="sh-clean"
        )
        preassigned_ids = [
            _create_job(
                db,
                org=org,
                project=project,
                revision=revision,
                user=user,
                queued_at=base_time + timedelta(seconds=i),
                payload_json={"target_worker_type": WorkerType.SELF_HOSTED.value},
                worker_id=other_worker.id,
            ).id
            for i in range(25)
        ]
        target = _create_job(
            db,
            org=org,
            project=project,
            revision=revision,
            user=user,
            queued_at=base_time + timedelta(seconds=100),
            payload_json={"target_worker_type": WorkerType.SELF_HOSTED.value},
        )
        db.commit()

        claimed = claim_next_job(db, worker)
        db.commit()
        assert claimed is not None
        assert claimed.id == target.id
        assert claim_next_job(db, worker) is None

        rows = db.execute(select(EdaJob).where(EdaJob.id.in_(preassigned_ids))).scalars().all()
        assert len(rows) == 25
        for row in rows:
            assert row.status == JobStatus.QUEUED
            assert row.worker_id == other_worker.id
    finally:
        db.close()


@pytest.mark.integration
def test_deterministic_queue_ordering_queued_at_then_id(
    isolated_env: dict[str, object],
) -> None:
    t1 = datetime(2026, 1, 1, 0, 0, 1, tzinfo=UTC)
    t2 = datetime(2026, 1, 1, 0, 0, 2, tzinfo=UTC)
    t3 = datetime(2026, 1, 1, 0, 0, 3, tzinfo=UTC)

    low_id = uuid.UUID("00000000-0000-0000-0000-000000000001")
    high_id = uuid.UUID("00000000-0000-0000-0000-000000000002")

    db = get_session_factory()()
    try:
        user, org, project, revision = _seed_org_context(db, "ordering")
        worker = _create_worker(
            db, worker_type=WorkerType.SELF_HOSTED, organization_id=org.id, name="sh-order"
        )
        # Insert out of order; tie on t2 must break by id ASC.
        j_t3 = _create_job(
            db,
            org=org,
            project=project,
            revision=revision,
            user=user,
            queued_at=t3,
            payload_json={"target_worker_type": WorkerType.SELF_HOSTED.value},
        )
        j_t2_high = _create_job(
            db,
            org=org,
            project=project,
            revision=revision,
            user=user,
            queued_at=t2,
            payload_json={"target_worker_type": None},
            job_id=high_id,
        )
        j_t2_low = _create_job(
            db,
            org=org,
            project=project,
            revision=revision,
            user=user,
            queued_at=t2,
            payload_json={},
            job_id=low_id,
        )
        j_t1 = _create_job(
            db,
            org=org,
            project=project,
            revision=revision,
            user=user,
            queued_at=t1,
            payload_json={"target_worker_type": ""},
        )
        db.commit()

        claimed_ids: list[uuid.UUID] = []
        for _ in range(4):
            claimed = claim_next_job(db, worker)
            db.commit()
            assert claimed is not None
            claimed_ids.append(claimed.id)

        assert claimed_ids == [j_t1.id, j_t2_low.id, j_t2_high.id, j_t3.id]
        assert claim_next_job(db, worker) is None
    finally:
        db.close()


@pytest.mark.integration
def test_concurrent_workers_claim_distinct_jobs_behind_25_cloud_jobs(
    isolated_env: dict[str, object],
) -> None:
    base_time = datetime(2026, 1, 1, tzinfo=UTC)
    session_factory = get_session_factory()
    db = session_factory()
    try:
        user, org, project, revision = _seed_org_context(db, "concurrent")
        worker_a = _create_worker(
            db, worker_type=WorkerType.SELF_HOSTED, organization_id=org.id, name="sh-a"
        )
        worker_b = _create_worker(
            db, worker_type=WorkerType.SELF_HOSTED, organization_id=org.id, name="sh-b"
        )
        cloud_ids = [
            _create_job(
                db,
                org=org,
                project=project,
                revision=revision,
                user=user,
                queued_at=base_time + timedelta(seconds=i),
                payload_json={"target_worker_type": WorkerType.CLOUD.value},
            ).id
            for i in range(25)
        ]
        sh_ids = {
            _create_job(
                db,
                org=org,
                project=project,
                revision=revision,
                user=user,
                queued_at=base_time + timedelta(seconds=100 + idx),
                payload_json={"target_worker_type": WorkerType.SELF_HOSTED.value},
            ).id
            for idx in range(2)
        }
        db.commit()
        worker_ids = [worker_a.id, worker_b.id]
    finally:
        db.close()

    barrier = threading.Barrier(2)

    def _claim(wid: uuid.UUID) -> uuid.UUID | None:
        s = session_factory()
        try:
            w = s.get(Worker, wid)
            assert w is not None
            # Release SQLite DEFERRED read snapshot before barrier to avoid read->write lock errors.
            s.expunge(w)
            s.rollback()
            barrier.wait(timeout=5)
            claimed = claim_next_job(s, w)
            s.commit()
            return claimed.id if claimed is not None else None
        finally:
            s.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(_claim, worker_ids))

    assert all(r is not None for r in results)
    assert set(results) == sh_ids

    verify_db = session_factory()
    try:
        _assert_all_queued_unowned(verify_db, cloud_ids)
    finally:
        verify_db.close()


@pytest.mark.integration
def test_invalid_or_non_string_target_worker_types_do_not_starve(
    isolated_env: dict[str, object],
) -> None:
    base_time = datetime(2026, 1, 1, tzinfo=UTC)
    db = get_session_factory()()
    try:
        user, org, project, revision = _seed_org_context(db, "invalid-types")
        sh_worker = _create_worker(
            db, worker_type=WorkerType.SELF_HOSTED, organization_id=org.id, name="sh-valid"
        )
        bogus_values: list[Any] = ["GPU", "   ", 0, False, True, ["CLOUD"], {"a": 1}]
        bogus_ids = [
            _create_job(
                db,
                org=org,
                project=project,
                revision=revision,
                user=user,
                queued_at=base_time + timedelta(seconds=i),
                payload_json={"target_worker_type": val},
            ).id
            for i, val in enumerate(bogus_values)
        ]
        eligible = _create_job(
            db,
            org=org,
            project=project,
            revision=revision,
            user=user,
            queued_at=base_time + timedelta(seconds=100),
            payload_json={"target_worker_type": WorkerType.SELF_HOSTED.value},
        )
        db.commit()

        claimed = claim_next_job(db, sh_worker)
        db.commit()
        assert claimed is not None
        assert claimed.id == eligible.id
        _assert_all_queued_unowned(db, bogus_ids)
    finally:
        db.close()


@pytest.mark.postgres
def test_postgres_concurrent_skip_locked_behind_25_cloud_jobs() -> None:
    pg_url = os.environ.get("VLSI_TEST_POSTGRES_URL")
    if not pg_url:
        pytest.skip("VLSI_TEST_POSTGRES_URL is not set")

    engine = build_engine(pg_url)
    Base.metadata.create_all(bind=engine)
    session_factory = sessionmaker(
        bind=engine, autocommit=False, autoflush=False, expire_on_commit=False
    )

    base_time = datetime(2026, 1, 1, tzinfo=UTC)
    db = session_factory()
    try:
        user, org, project, revision = _seed_org_context(db, "pg-filter")
        worker_a = _create_worker(
            db, worker_type=WorkerType.SELF_HOSTED, organization_id=org.id, name="pg-sh-a"
        )
        worker_b = _create_worker(
            db, worker_type=WorkerType.SELF_HOSTED, organization_id=org.id, name="pg-sh-b"
        )
        cloud_ids = [
            _create_job(
                db,
                org=org,
                project=project,
                revision=revision,
                user=user,
                queued_at=base_time + timedelta(seconds=i),
                payload_json={"target_worker_type": WorkerType.CLOUD.value},
            ).id
            for i in range(25)
        ]
        sh_ids = {
            _create_job(
                db,
                org=org,
                project=project,
                revision=revision,
                user=user,
                queued_at=base_time + timedelta(seconds=100 + idx),
                payload_json={"target_worker_type": WorkerType.SELF_HOSTED.value},
            ).id
            for idx in range(2)
        }
        db.commit()
        worker_ids = [worker_a.id, worker_b.id]
    finally:
        db.close()

    start_barrier = threading.Barrier(2)
    both_claimed_barrier = threading.Barrier(2)

    def _claim_holding_tx(wid: uuid.UUID) -> uuid.UUID | None:
        s = session_factory()
        try:
            w = s.get(Worker, wid)
            assert w is not None
            start_barrier.wait(timeout=5)
            claimed = claim_next_job(s, w)
            if claimed is not None:
                # Hold the open transaction briefly to verify SKIP LOCKED lets
                # both concurrent workers lock and claim distinct rows.
                both_claimed_barrier.wait(timeout=5)
            s.commit()
            return claimed.id if claimed is not None else None
        finally:
            s.close()

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(_claim_holding_tx, worker_ids))

        assert all(r is not None for r in results)
        assert set(results) == sh_ids

        check_db = session_factory()
        try:
            _assert_all_queued_unowned(check_db, cloud_ids)
            claimed_rows = (
                check_db.execute(select(EdaJob).where(EdaJob.id.in_(sh_ids))).scalars().all()
            )
            assert len(claimed_rows) == 2
            assert {r.status for r in claimed_rows} == {JobStatus.CLAIMED}
            assert {r.worker_id for r in claimed_rows} == set(worker_ids)
        finally:
            check_db.close()
    finally:
        engine.dispose()
