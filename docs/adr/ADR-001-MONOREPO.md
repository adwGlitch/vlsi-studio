# ADR-001: Monorepo Architecture

- **Status:** Accepted
- **Date:** 2026-12-29

## Context

VLSI Studio coordinates a Next.js web IDE, a FastAPI control plane, shared TypeScript packages, Python worker agents, future EDA engine adapters, and core hardware IR libraries.

## Decision

Use a single monorepo organized by domain (`apps/`, `packages/`, `core/`, `engines/`, `workers/`, `infrastructure/`, `docs/`, `tests/`, `scripts/`) managed via `pnpm` workspaces for Node/TypeScript and a unified `pyproject.toml` for Python linting, typing, and testing.

## Consequences

- Atomic cross-layer changes (API contract + shared-types + frontend consumer in one PR).
- Strict module boundaries prevent frontend coupling to backend internals and avoid premature microservice sprawl.
