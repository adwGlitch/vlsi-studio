# Verified Docker Hub OCI index digest (python:3.11-slim) — 2026-12-29
FROM python:3.11-slim@sha256:460ebf263e489b10d56154d7e3f4380623a3dbbb28c1c71d49a0a9766864801d

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

RUN apt-get update && apt-get upgrade -y --no-install-recommends && \
    rm -rf /var/lib/apt/lists/* && \
    groupadd --system --gid 10002 vlsiagent && \
    useradd --system --uid 10002 --gid vlsiagent --home /home/vlsiagent --create-home vlsiagent

WORKDIR /app
COPY workers/self-hosted-agent/requirements.lock /app/requirements.lock
RUN pip install --no-cache-dir --upgrade "pip>=25.0" "setuptools>=78.1.1" "wheel>=0.46.2" "jaraco.context>=6.1.0" && \
    pip install --no-cache-dir -r /app/requirements.lock && \
    python -m pip uninstall -y setuptools wheel pip && \
    rm -rf /usr/local/lib/python3.11/ensurepip /usr/local/bin/pip*

COPY --chown=vlsiagent:vlsiagent workers/common/vlsi_worker_common /app/vlsi_worker_common
COPY --chown=vlsiagent:vlsiagent workers/reference-worker/reference_worker /app/reference_worker
COPY --chown=vlsiagent:vlsiagent workers/self-hosted-agent/agent /app/agent

ENV PYTHONPATH=/app
USER vlsiagent:vlsiagent

CMD ["python", "-m", "agent.main"]
