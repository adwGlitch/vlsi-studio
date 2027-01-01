# Development Setup Guide

## Prerequisites

- **Docker Engine / Docker Compose v2** (recommended full stack: PostgreSQL 16, Redis 7, MinIO, API, Cloud Worker, Web)
- **Node.js** `>= 20.18.0` and **pnpm** `10.x`
- **Python** `3.11+`

## Option A: Full Stack with Docker Compose

```bash
cp .env.example .env
# Edit .env and replace JWT/bootstrap secrets for any shared environment.
docker compose up --build
```

Services started:

- Web IDE: `http://localhost:3000`
- FastAPI API / Swagger: `http://localhost:8000/api/v1/docs`
- MinIO Console: `http://localhost:9001`

## Option B: Local Standalone Development (Without Docker)

Use SQLite, local filesystem storage, in-process event bus, and eager reference job execution for fast local development:

```powershell
# 1. Python environment
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r apps/api/requirements.lock

# 2. Start API (localhost:8000)
.\.venv\Scripts\python.exe scripts/run_local_api.py

# 3. Install & start Web IDE (localhost:3000)
pnpm install
pnpm dev
```

## Running Tests & Quality Checks

```powershell
# Backend, worker, agent, integration & security tests
.\.venv\Scripts\pytest.exe -v

# Python lint, format & typecheck
.\.venv\Scripts\ruff.exe check apps workers core engines tests
.\.venv\Scripts\ruff.exe format --check apps workers core engines tests
.\.venv\Scripts\pyright.exe

# Frontend lint, typecheck, unit tests & production build
pnpm typecheck
pnpm --filter @vlsi-studio/web lint
pnpm --filter @vlsi-studio/web test
pnpm --filter @vlsi-studio/web build
```

## Running a Self-Hosted Worker Agent

1. Sign in to VLSI Studio -> **Settings** -> **Provision Agent Token**.
2. Copy the one-time `wk_...` token.
3. Run the agent outbound against your API URL:

```bash
VLSI_AGENT_API_URL=http://localhost:8000 \
VLSI_AGENT_WORKER_TOKEN=wk_your_provisioned_token \
VLSI_AGENT_WORKER_NAME=lab-node-01 \
VLSI_AGENT_EXECUTION_MODE=docker \
PYTHONPATH=workers/common:workers/reference-worker:workers/self-hosted-agent \
python -m agent.main
```
