# ADR-002: Technology Stack

- **Status:** Accepted
- **Date:** 2026-12-29

## Decision

- **Frontend:** Next.js 15 (App Router), React 19, TypeScript, Tailwind CSS v4, Monaco Editor, React Flow (`@xyflow/react`), Three.js, Zustand, Zod, Lucide icons, Vitest, ESLint, Prettier.
- **Backend:** Python 3.11, FastAPI, SQLAlchemy 2.0, Alembic, Pydantic v2, PostgreSQL 16, Redis 7, Celery 5, WebSockets, boto3 (MinIO/S3).
- **Security:** Argon2id (`argon2-cffi`), HTTP-only cookie JWT + opaque rotating revocable refresh tokens, defense-in-depth CSRF header (`X-Requested-With: VLSI-Studio`).
- **Infrastructure:** Docker, Docker Compose (explicitly deferring Kubernetes until multi-node scale demands it), GitHub Actions, Trivy.

## Consequences

- Strong typing end-to-end (Pydantic v2 ↔ OpenAPI ↔ Zod).
- Fast iteration locally with Python & pnpm while keeping parity with containerized PostgreSQL/Redis/MinIO deployment.
