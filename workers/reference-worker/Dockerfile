# Pin immutable image digest in CI via: docker buildx imagetools inspect python:3.11.11-slim
FROM python:3.11.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

RUN groupadd --system --gid 10001 vlsi && \
    useradd --system --uid 10001 --gid vlsi --home /nonexistent --shell /usr/sbin/nologin vlsi && \
    mkdir -p /app /workspace/input /workspace/output && \
    chown -R vlsi:vlsi /app /workspace

WORKDIR /app
COPY workers/common/vlsi_worker_common /app/vlsi_worker_common
COPY workers/reference-worker/reference_worker /app/reference_worker

USER vlsi:vlsi
ENV PYTHONPATH=/app

ENTRYPOINT ["python", "-m", "reference_worker.task"]
