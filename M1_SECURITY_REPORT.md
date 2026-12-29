# VLSI Studio — M1 Security Report

**Target Release:** `v0.1.0-m1` (Release Candidate)  
**Assessment Date:** 2026-12-29

## 1. Dependency Vulnerability Audits

### Node.js / Frontend (`pnpm audit`)

- **Initial scan (`8d765c4`):** **7 Critical, 21 High, 26 Moderate, 3 Low** vulnerabilities (`next@15.2.4` RCE advisories including `GHSA-9qr9-h5gf-34mp`, `GHSA-p293-qw3h-jr36`; `vitest@3.0.9`/`tinypool` RCE `GHSA-5gmw-xhrv-c9v3`; `zod@3.24.2` DoS; transitive `postcss`, `sharp`, `dompurify`, `parse5`, `@eslint/plugin-kit`).
- **Remediation applied (`feature/m1-security-hardening`):**
  - `next` & `eslint-config-next`: `15.2.4` → `15.5.31`
  - `eslint`: `9.22.0` → `9.39.5`
  - `vitest`: `3.0.9` → `5.1.2`
  - `zod`: `3.24.2` → `4.6.7` (updated `z.record(key, val)` and `z.ZodType<T, unknown>` signatures)
  - `pnpm.overrides`: `postcss >=8.5.23`, `sharp >=0.35.5`, `dompurify >=3.5.0`, `parse5 >=8.1.1`, `@eslint/plugin-kit >=0.3.4`
  - Tightened `.github/workflows/security.yml` to fail on high/critical findings (`exit-code: "1"`, removed `|| true`).
- **Re-scan result:** `pnpm audit --audit-level=moderate` → **`No known vulnerabilities found` (exit 0)**.

### Python / Backend (`pip-audit`)

- Scanned pinned lockfile [apps/api/requirements.lock](apps/api/requirements.lock) using `pip-audit -r apps/api/requirements.lock --strict`.
- **Result:** **`No known vulnerabilities found` (exit 0)**.

### Deprecation Notices Observed

- `eslint@9.39.5` (npm deprecation warning; migration to ESLint 10 deferred to M2 alongside plugin compatibility).
- `whatwg-encoding@3.1.1` (transitive test-only dependency via `jsdom`).
- `StarletteDeprecationWarning` in `TestClient` (`httpx2` transition upstream).
- Outdated non-vulnerable Python packages noted (`argon2-cffi 23.1.0 → 25.1.0`, `redis 5.3.1 → 8.2.1`, `SQLAlchemy 2.0.59 → 2.1.10`, `structlog 25.5.0 → 26.1.0`); held at current major/tested pins to avoid unverified major churn during M1 RC.

## 2. Secret & Static Pattern Scan

Scanned all **174 Git-tracked files** for AWS keys (`AKIA...`), GitHub PATs (`ghp_...`), API keys (`sk-...`), PEM private keys, `shell=True`, `eval`/`exec`, and `localStorage` auth token usage:

- **0 secrets detected.**
- **0 `localStorage` auth token reads/writes detected.**
- **0 `eval`/`exec` calls detected.**
- **0 executable `shell=True` calls detected** (1 docstring mention in `engines/common/vlsi_engines/base.py:65` prohibiting `shell=True`).

## 3. Application Security Controls Verified

| Control                                        | Verification Method                                                                         | Result   |
| ---------------------------------------------- | ------------------------------------------------------------------------------------------- | -------- |
| Argon2id password hashing + HTTP-only cookies  | Pytest + Playwright (`localStorage` inspected)                                              | **PASS** |
| Refresh token rotation & revocation            | `test_auth_cookies_refresh_rotation_and_logout`                                             | **PASS** |
| SameSite host cookie scoping                   | Verified live in Playwright (`127.0.0.1` vs `localhost` rejected cookie with `401`)         | **PASS** |
| CSRF header (`X-Requested-With: VLSI-Studio`)  | `test_cross_tenant_isolation_and_csrf_and_malicious_inputs`                                 | **PASS** |
| Cross-tenant RBAC isolation (API + UI)         | Pytest (`403`) + Playwright User B accessing User A project (`403` + alert, zero data leak) | **PASS** |
| Authenticated WebSockets                       | `test_websocket_rejects_unauthenticated_connection` + live event check                      | **PASS** |
| Path traversal & server-generated storage keys | Pytest (`../`, `/etc/passwd`, `C:\win.ini`, null byte rejected with `400`)                  | **PASS** |
| Empty / oversized file upload rejection        | Pytest (`400` empty, `413` > limit)                                                         | **PASS** |
| Command injection & task allowlist             | Pytest (`config_json={"command":"whoami"}` → `400`, disallowed task rejected)               | **PASS** |
| Credential redaction in logs & audit logs      | Pytest (`Authorization: Bearer <token>`, `api_key=...`, passwords redacted)                 | **PASS** |
| Invalid job state transition rejection         | Pytest (`SUCCESS → CANCELLED` → `409`)                                                      | **PASS** |
| Invalid worker token rejection                 | Pytest (`401`)                                                                              | **PASS** |

## 4. Worker Isolation Review & Pending Scans

- **Code review of `ContainerManager`:** Uses non-root reference image (`uid 10001`), `network_mode="none"`, `read_only=True`, `cap_drop=["ALL"]`, `no-new-privileges:true`, `pids_limit=64`, `mem_limit="256m"`, `nano_cpus=500_000_000`, read-only input mount, noexec/nosuid tmpfs, and `finally` forced cleanup.
- **Pending live runtime verification:**
  - Actual Docker container execution & runtime escape/resource-limit testing (Docker unavailable on host).
  - Trivy container image & filesystem scan (`trivy` unavailable locally; configured as blocking job in `.github/workflows/security.yml`).
  - Immutable `@sha256:` base image digest pinning in Dockerfiles once inspected via `docker buildx imagetools inspect` in CI.
