"""Job lifecycle state machine enforcement."""

from __future__ import annotations

from app.errors import AppError
from app.models import JobStatus

ALLOWED_JOB_TRANSITIONS: dict[JobStatus, frozenset[JobStatus]] = {
    JobStatus.QUEUED: frozenset({JobStatus.CLAIMED, JobStatus.CANCELLED}),
    JobStatus.CLAIMED: frozenset(
        {
            JobStatus.RUNNING,
            JobStatus.QUEUED,
            JobStatus.FAILED,
            JobStatus.CANCELLED,
            JobStatus.TIMEOUT,
        }
    ),
    JobStatus.RUNNING: frozenset(
        {
            JobStatus.SUCCESS,
            JobStatus.FAILED,
            JobStatus.CANCELLED,
            JobStatus.TIMEOUT,
            JobStatus.QUEUED,  # worker crash recovery retry
        }
    ),
    JobStatus.SUCCESS: frozenset(),
    JobStatus.FAILED: frozenset(),
    JobStatus.CANCELLED: frozenset(),
    JobStatus.TIMEOUT: frozenset(),
}

TERMINAL_JOB_STATUSES: frozenset[JobStatus] = frozenset(
    {JobStatus.SUCCESS, JobStatus.FAILED, JobStatus.CANCELLED, JobStatus.TIMEOUT}
)


def validate_job_transition(current: JobStatus, target: JobStatus) -> None:
    allowed = ALLOWED_JOB_TRANSITIONS.get(current, frozenset())
    if target not in allowed:
        raise AppError(
            status_code=409,
            code="INVALID_JOB_TRANSITION",
            message=f"Invalid job status transition from {current.value} to {target.value}",
            details={
                "current_status": current.value,
                "target_status": target.value,
                "allowed_transitions": sorted(s.value for s in allowed),
            },
        )
