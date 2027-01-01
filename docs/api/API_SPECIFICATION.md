# API Specification (`/api/v1`)

Machine-readable OpenAPI 3.1 schema is served live at `/api/v1/openapi.json` (Swagger UI: `/api/v1/docs`) and can be exported with `python scripts/export_openapi.py` to `docs/api/openapi.json`.

## Error Envelope

All errors follow a consistent JSON structure:

```json
{
  "error": {
    "code": "INVALID_JOB_TRANSITION",
    "message": "Invalid job status transition from SUCCESS to CANCELLED",
    "request_id": "550e8400-e29b-41d4-a716-446655440000",
    "details": {}
  }
}
```

## Authentication & CSRF

- Browser auth uses HTTP-only cookies (`vlsi_access_token`, `vlsi_refresh_token`).
- State-changing browser requests require `X-Requested-With: VLSI-Studio`.
- Worker endpoints require `X-Worker-Token: wk_...`.

## Endpoint Summary

| Group     | Method & Path                        | Auth                   | Notes                                            |
| --------- | ------------------------------------ | ---------------------- | ------------------------------------------------ |
| Health    | `GET /health`                        | Public                 | Liveness probe                                   |
| Health    | `GET /health/ready`                  | Public                 | Checks DB, object storage, and Redis             |
| Metrics   | `GET /metrics`                       | Public                 | Prometheus-format basic counters                 |
| Catalog   | `GET /engines`                       | Public                 | Planned open-source EDA engine catalog           |
| Auth      | `POST /auth/register`                | CSRF                   | Creates user + default workspace + cookies       |
| Auth      | `POST /auth/login`                   | CSRF                   | Argon2id verification + cookies                  |
| Auth      | `POST /auth/refresh`                 | Cookie + CSRF          | Rotates refresh token, revokes previous          |
| Auth      | `POST /auth/logout`                  | Cookie + CSRF          | Revokes refresh session & clears cookies         |
| Auth      | `GET /auth/me`                       | User                   | Current authenticated user                       |
| Dashboard | `GET /dashboard/summary`             | User                   | Counts, recent projects/jobs, workers            |
| Orgs      | `POST /organizations`                | User + CSRF            | Create workspace (caller = `OWNER`)              |
| Orgs      | `GET /organizations`                 | User                   | Paginated list of memberships                    |
| Orgs      | `GET /organizations/{id}`            | Org `VIEWER`           | Workspace details                                |
| Orgs      | `GET /organizations/{id}/members`    | Org `VIEWER`           | Member list                                      |
| Orgs      | `POST /organizations/{id}/members`   | Org `ADMIN` + CSRF     | Add existing user by email                       |
| Orgs      | `GET /organizations/{id}/audit-logs` | Org `ADMIN`            | Redacted audit entries                           |
| PDKs      | `GET /pdks`                          | User                   | Platform presets + org PDKs                      |
| PDKs      | `POST /pdks`                         | Org `ADMIN` + CSRF     | Register org-scoped PDK metadata                 |
| Projects  | `POST /projects`                     | Org `ENGINEER` + CSRF  | Create project                                   |
| Projects  | `GET /projects`                      | User                   | RBAC-filtered paginated search                   |
| Projects  | `GET /projects/{id}`                 | Proj `VIEWER`          | Project details                                  |
| Projects  | `PATCH /projects/{id}`               | Proj `ENGINEER` + CSRF | Update metadata                                  |
| Projects  | `DELETE /projects/{id}`              | Proj `ADMIN` + CSRF    | Delete project                                   |
| Revisions | `POST /projects/{id}/revisions`      | Proj `ENGINEER` + CSRF | Create `OPEN` (or `auto_seal`) revision          |
| Revisions | `GET /projects/{id}/revisions`       | Proj `VIEWER`          | Paginated revision history                       |
| Revisions | `GET /revisions/{id}`                | Proj `VIEWER`          | Revision details & manifest                      |
| Revisions | `POST /revisions/{id}/seal`          | Proj `ENGINEER` + CSRF | Freeze SHA-256 manifest permanently              |
| Files     | `POST /revisions/{id}/files`         | Proj `ENGINEER` + CSRF | Upload multipart file (`OPEN` rev only)          |
| Files     | `GET /revisions/{id}/files`          | Proj `VIEWER`          | List revision files & hashes                     |
| Files     | `GET /files/{id}`                    | Proj `VIEWER`          | File metadata                                    |
| Files     | `GET /files/{id}/download`           | Proj `VIEWER`          | Stream file with `X-Content-SHA256`              |
| Jobs      | `POST /jobs`                         | Proj `ENGINEER` + CSRF | Submit `REFERENCE` job (`501` for planned types) |
| Jobs      | `GET /jobs`                          | User                   | Filterable paginated jobs                        |
| Jobs      | `GET /jobs/{id}`                     | Proj `VIEWER`          | Job details                                      |
| Jobs      | `POST /jobs/{id}/cancel`             | Proj `ENGINEER` + CSRF | Validated cancellation                           |
| Jobs      | `GET /jobs/{id}/events`              | Proj `VIEWER`          | Ordered events & logs                            |
| Jobs      | `GET /jobs/{id}/artifacts`           | Proj `VIEWER`          | Output artifact metadata                         |
| Artifacts | `GET /artifacts/{id}/download`       | Proj `VIEWER`          | Download with `X-Content-SHA256`                 |
| Workers   | `GET /workers`                       | User                   | Platform & org workers                           |
| Workers   | `POST /workers/provision`            | Org `ADMIN` + CSRF     | Issue one-time self-hosted token                 |
| Workers   | `POST /workers/register`             | Worker Token           | Register host resources & capabilities           |
| Workers   | `POST /workers/heartbeat`            | Worker Token           | Update health & CPU/RAM telemetry                |
| Workers   | `POST /workers/jobs/claim`           | Worker Token           | Outbound job claim (`204` if empty)              |
| Workers   | `GET /workers/jobs/{id}/files/{fid}` | Worker Token           | Download assigned revision file                  |
| Workers   | `POST /workers/jobs/{id}/events`     | Worker Token           | Append sanitized log/event                       |
| Workers   | `POST /workers/jobs/{id}/status`     | Worker Token           | Validated state transition                       |
| Workers   | `POST /workers/jobs/{id}/artifacts`  | Worker Token           | Upload checksummed artifact                      |
| Workers   | `POST /workers/recover`              | Admin + CSRF           | Trigger stale worker/job recovery                |
| Realtime  | `WS /ws/jobs/{job_id}`               | Cookie (Proj `VIEWER`) | Live job updates                                 |
| Realtime  | `WS /ws/events`                      | Cookie                 | Live org job/worker stream                       |
