# Pin immutable image digest in CI via: docker buildx imagetools inspect python:3.11.11-slim
FROM python:3.11.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

RUN groupadd --system --gid 10002 vlsiagent && \
    useradd --system --uid 10002 --gid vlsiagent --home /home/vlsiagent --create-home vlsiagent

WORKDIR /app
RUN pip install --no-cache-dir \
    "pydantic>=2.9,<3" \
    "pydantic-settings>=2.6,<3" \
    "httpx>=0.27,<1" \
    "psutil>=6.0,<8" \
    "docker>=7.1,<8"

COPY workers/common/vlsi_worker_common /app/vlsi_worker_common
COPY workers/reference-worker/reference_worker /app/reference_worker
COPY workers/self-hosted-agent/agent /app/agent

ENV PYTHONPATH=/app
USER vlsiagent:vlsiagent

CMD ["python", "-m", "agent.main"]
