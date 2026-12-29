# Verified Docker Hub OCI index digest (linux/amd64, linux/arm64/v8) — 2026-12-29
FROM python:3.11.11-slim@sha256:081075da77b2b55c23c088251026fb69a7b2bf92471e491ff5fd75c192fd38e5

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

RUN groupadd --system --gid 10001 vlsi && \
    useradd --system --uid 10001 --gid vlsi --home /nonexistent --shell /usr/sbin/nologin vlsi && \
    mkdir -p /app /workspace/input /workspace/output && \
    chown -R vlsi:vlsi /app /workspace

WORKDIR /app
COPY --chown=vlsi:vlsi workers/common/vlsi_worker_common /app/vlsi_worker_common
COPY --chown=vlsi:vlsi workers/reference-worker/reference_worker /app/reference_worker

USER vlsi:vlsi
ENV PYTHONPATH=/app

ENTRYPOINT ["python", "-m", "reference_worker.task"]
