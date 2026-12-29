# Pin immutable image digest in CI via: docker buildx imagetools inspect python:3.11.11-slim
FROM python:3.11.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

RUN groupadd --system --gid 10001 vlsi && \
    useradd --system --uid 10001 --gid vlsi --home /home/vlsi --create-home vlsi

WORKDIR /app

COPY apps/api/pyproject.toml /app/apps/api/pyproject.toml
COPY apps/api/requirements.lock /app/apps/api/requirements.lock
RUN pip install --no-cache-dir -r /app/apps/api/requirements.lock

COPY apps/api /app/apps/api
COPY workers/common /app/workers/common
COPY workers/reference-worker /app/workers/reference-worker
COPY workers/cloud-worker /app/workers/cloud-worker
COPY engines/common /app/engines/common
COPY core/vlsi-ir /app/core/vlsi-ir

ENV PYTHONPATH=/app/apps/api:/app/workers/common:/app/workers/reference-worker:/app/workers/cloud-worker:/app/engines/common:/app/core/vlsi-ir

USER vlsi:vlsi
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
