# Verified Docker Hub OCI index digest (python:3.11-slim) — 2026-12-29
FROM python:3.11-slim@sha256:460ebf263e489b10d56154d7e3f4380623a3dbbb28c1c71d49a0a9766864801d

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

RUN apt-get update && apt-get upgrade -y --no-install-recommends && \
    rm -rf /var/lib/apt/lists/* && \
    groupadd --system --gid 10001 vlsi && \
    useradd --system --uid 10001 --gid vlsi --home /home/vlsi --create-home vlsi

WORKDIR /app

COPY apps/api/pyproject.toml /app/apps/api/pyproject.toml
COPY apps/api/requirements.lock /app/apps/api/requirements.lock
RUN pip install --no-cache-dir --upgrade "pip>=25.0" "setuptools>=78.1.1" "wheel>=0.46.2" "jaraco.context>=6.1.0" && \
    pip install --no-cache-dir -r /app/apps/api/requirements.lock && \
    python -m pip uninstall -y setuptools wheel pip && \
    rm -rf /usr/local/lib/python3.11/ensurepip /usr/local/bin/pip*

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
