# Verified Docker Hub OCI index digest (linux/amd64, linux/arm64/v8) — 2026-12-29
FROM python:3.11.11-slim@sha256:081075da77b2b55c23c088251026fb69a7b2bf92471e491ff5fd75c192fd38e5

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

RUN groupadd --system --gid 10001 vlsi && \
    useradd --system --uid 10001 --gid vlsi --home /home/vlsi --create-home vlsi

WORKDIR /app

COPY apps/api/pyproject.toml /app/apps/api/pyproject.toml
COPY apps/api/requirements.lock /app/apps/api/requirements.lock
RUN pip install --no-cache-dir -r /app/apps/api/requirements.lock

COPY --chown=vlsi:vlsi apps/api /app/apps/api
COPY --chown=vlsi:vlsi workers/common /app/workers/common
COPY --chown=vlsi:vlsi workers/reference-worker /app/workers/reference-worker
COPY --chown=vlsi:vlsi workers/cloud-worker /app/workers/cloud-worker
COPY --chown=vlsi:vlsi engines/common /app/engines/common
COPY --chown=vlsi:vlsi core/vlsi-ir /app/core/vlsi-ir
COPY --chown=vlsi:vlsi infrastructure/storage/init_s3_bucket.py /app/infrastructure/storage/init_s3_bucket.py

ENV PYTHONPATH=/app/apps/api:/app/workers/common:/app/workers/reference-worker:/app/workers/cloud-worker:/app/engines/common:/app/core/vlsi-ir

USER vlsi:vlsi
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
