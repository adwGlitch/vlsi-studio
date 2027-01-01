# ADR-005: Immutable Sealed Design Revisions

- **Status:** Accepted
- **Date:** 2026-12-29

## Context

Reproducible EDA flows require guarantees that simulation, synthesis, and physical design runs operate on byte-identical source inputs and can always be audited later.

## Decision

Model `design_revisions` with a two-state lifecycle:

1. `OPEN` — staging state allowing engineers to upload source files via `POST /api/v1/revisions/{id}/files`.
2. `SEALED` — permanently immutable snapshot finalized via `POST /api/v1/revisions/{id}/seal` (or `auto_seal: true` on creation). Sealing computes a deterministic canonical JSON manifest and SHA-256 `manifest_hash`.

Immutability is enforced in three places: API validation (`409 REVISION_IMMUTABLE`), SQLAlchemy `before_update`/`before_delete` hooks, and a PostgreSQL trigger (`trg_design_revisions_immutable`). Job submission rejects `OPEN` revisions (`409 REVISION_NOT_SEALED`). Large file bytes live exclusively in S3/MinIO object storage under server-generated keys.

## Consequences

- Every job execution references an exact cryptographic snapshot.
- Changes require creating a new revision linked via `parent_revision_id`, preserving full lineage.
