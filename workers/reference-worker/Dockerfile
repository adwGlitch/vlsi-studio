# Verified Docker Hub OCI index digest (python:3.11-slim) — 2026-12-29
FROM python:3.11-slim@sha256:460ebf263e489b10d56154d7e3f4380623a3dbbb28c1c71d49a0a9766864801d

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

RUN apt-get update && apt-get upgrade -y --no-install-recommends && \
    rm -rf /var/lib/apt/lists/* && \
    pip install --no-cache-dir --upgrade "pip>=25.0" "setuptools>=78.1.1" "wheel>=0.46.2" "jaraco.context>=6.1.0" && \
    rm -rf /usr/local/lib/python3.11/ensurepip/_bundled && \
    groupadd --system --gid 10001 vlsi && \
    useradd --system --uid 10001 --gid vlsi --home /nonexistent --shell /usr/sbin/nologin vlsi && \
    mkdir -p /app /workspace/input /workspace/output && \
    chown -R vlsi:vlsi /app /workspace

WORKDIR /app
COPY --chown=vlsi:vlsi workers/common/vlsi_worker_common /app/vlsi_worker_common
COPY --chown=vlsi:vlsi workers/reference-worker/reference_worker /app/reference_worker

USER vlsi:vlsi
ENV PYTHONPATH=/app

ENTRYPOINT ["python", "-m", "reference_worker.task"]
