# apps/api

VLSI Studio control-plane backend built with **FastAPI**, **SQLAlchemy 2.0**, **Alembic**, **PostgreSQL**, **Redis / Celery**, **S3 / MinIO**, and **WebSockets**.

## Key Features (M1)

- HTTP-only cookie sessions with Argon2id password hashing and rotating revocable refresh tokens.
- Organization & project RBAC (`OWNER`, `ADMIN`, `ENGINEER`, `VIEWER`).
- Immutable sealed design revisions with canonical SHA-256 manifests.
- Server-generated object-storage keys, streaming upload size caps, and checksum verification.
- Validated EDA job lifecycle state machine with idempotency, retries, timeouts, and stale worker recovery.
- Real-time authenticated WebSocket streams for job events and worker status.
- Health (`/api/v1/health`), readiness (`/api/v1/health/ready`), OpenAPI (`/api/v1/docs`), and metrics (`/api/v1/metrics`).
