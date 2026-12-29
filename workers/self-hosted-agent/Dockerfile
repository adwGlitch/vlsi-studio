# Verified Docker Hub OCI index digest (linux/amd64, linux/arm64/v8) — 2026-12-29
FROM python:3.11.11-slim@sha256:081075da77b2b55c23c088251026fb69a7b2bf92471e491ff5fd75c192fd38e5

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

RUN groupadd --system --gid 10002 vlsiagent && \
    useradd --system --uid 10002 --gid vlsiagent --home /home/vlsiagent --create-home vlsiagent

WORKDIR /app
COPY workers/self-hosted-agent/requirements.lock /app/requirements.lock
RUN pip install --no-cache-dir -r /app/requirements.lock

COPY --chown=vlsiagent:vlsiagent workers/common/vlsi_worker_common /app/vlsi_worker_common
COPY --chown=vlsiagent:vlsiagent workers/reference-worker/reference_worker /app/reference_worker
COPY --chown=vlsiagent:vlsiagent workers/self-hosted-agent/agent /app/agent

ENV PYTHONPATH=/app
USER vlsiagent:vlsiagent

CMD ["python", "-m", "agent.main"]
