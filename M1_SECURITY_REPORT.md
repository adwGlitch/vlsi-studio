# VLSI Studio — M1 Security Report

**Target Release:** `v0.1.0-m1` (Release Candidate)  
**Verified Code Commit:** `3e191718c5863e3e7274035bab53637388bb17a8`  
**Assessment Date:** 2026-12-31

## 1. Dependency & Container Vulnerability Audits

### Node.js / Frontend (`pnpm audit`)

- **Initial scan (`8d765c4`):** 7 Critical, 21 High, 26 Moderate, 3 Low (`next@15.2.4`, `vitest@3.0.9`, `zod@3.24.2`, transitive `postcss`, `sharp`, `dompurify`, `parse5`, `@eslint/plugin-kit`).
- **Remediated (`59d4e27` + Node 22 in `5bfa0d2`):** `next` & `eslint-config-next` `15.5.31`, `eslint` `9.39.5`, `vitest` `5.1.2`, `zod` `4.6.7`, `pnpm.overrides` for transitive deps, `engines.node >=22.0.0`.
- **CI result (`Security CI` [52914751026](https://github.com/adwGlitch/vlsi-studio/actions/runs/52914751026)):** `pnpm audit --audit-level=high` → **PASS (exit 0)**.

### Python / Backend & Agent (`pip-audit --strict`)

- Regenerated clean UTF-8 LF lockfiles without Windows-only `pywin32`: [apps/api/requirements.lock](apps/api/requirements.lock) (runtime), [apps/api/requirements-dev.lock](apps/api/requirements-dev.lock) (dev), [workers/self-hosted-agent/requirements.lock](workers/self-hosted-agent/requirements.lock) (16 pinned agent deps).
- Upgraded `redis` `5.3.1 → 6.4.0` and aligned `packaging` `26.4 → 26.3` to satisfy `kombu[redis]` (`celery==5.7.0`).
- **Results:** Local `pip-audit -r apps/api/requirements.lock --strict` → `No known vulnerabilities found` (exit 0). `Security CI` (`52914751026`) audited both `apps/api/requirements.lock` and `workers/self-hosted-agent/requirements.lock` with `--strict` → **PASS (exit 0)**.

### Trivy Filesystem & 5-Image Container Scans (`Security CI` [52914751026](https://github.com/adwGlitch/vlsi-studio/actions/runs/52914751026))

- **Action pin:** `aquasecurity/trivy-action@ed142fd0673e97e23eac54620cfb913e5ce36c25` (`v0.36.0` — replaced unavailable `0.29.0` tag).
- **Suppression audit:** **Zero** `.trivyignore` / `.trivyignore.yaml` files exist anywhere in the repository. No `|| true` or `continue-on-error` bypasses exist in `.github/workflows/security.yml`. Individual image scan steps emit JSON and `Enforce Trivy findings across all 5 images` fails (`sys.exit(1)`) if any JSON is missing or contains any fixed `CRITICAL`/`HIGH` finding.
- **Filesystem scan (`vuln,secret,misconfig`, `CRITICAL,HIGH`, `exit-code: "1"`):** **PASS** (no `ignore-unfixed`).
- **Container image scans (`CRITICAL,HIGH`, `ignore-unfixed: true`, enforced across all 5 images):**
  - `vlsi-studio/api:sec` — **PASS**
  - `vlsi-studio/worker:sec` — **PASS**
  - `vlsi-studio/reference-task:sec` — **PASS**
  - `vlsi-studio/self-hosted-agent:sec` — **PASS**
  - `vlsi-studio/web:sec` — **PASS**

### Genuine Remediation of `setuptools` (`CVE-2025-47273`) & `npm` Findings

- **`web.Dockerfile` runner stage:** Stripped `/usr/local/lib/node_modules/{npm,corepack}` and `/usr/local/bin/{npm,npx,corepack,yarn,yarnpkg}` (not needed by `node apps/web/server.js`). Cleared all 20 bundled-`npm` CVEs (`brace-expansion`, `cross-spawn`, `http-cache-semantics`, `ip-address`, `pacote`, `picomatch`, `sigstore`, `tar`).
- **All 4 Python runtime images:** On run `52574963893`, runtime inspection confirmed active `setuptools` was **`84.2.1`** (well past the `78.1.1` fix for `CVE-2025-47273`) with zero `70.3.0` `.dist-info` in `/usr`, alongside `pip/_vendor/bom.cdx.json`. Verified zero runtime imports of `pip`, `setuptools`, or `pkg_resources` in `apps/api/app` and `workers/`, then uninstalled `setuptools`, `wheel`, and `pip` and removed `/usr/local/lib/python3.11/ensurepip` and `/usr/local/bin/pip*` in the single build layer. This genuinely removes unnecessary runtime tooling rather than masking findings via `.trivyignore`.

## 2. Verified Immutable Base Image Digests

| Image                | Digest                                                                    | Used In                                                                         |
| -------------------- | ------------------------------------------------------------------------- | ------------------------------------------------------------------------------- |
| `python:3.11-slim`   | `sha256:460ebf263e489b10d56154d7e3f4380623a3dbbb28c1c71d49a0a9766864801d` | 4 Python Dockerfiles, `docker-compose.yml` (`minio-volume-init`), `backend.yml` |
| `node:22-alpine`     | `sha256:83d923b3c7447fd998cbada9d918d67f64efc7375a104f4ce681f0e8cd496400` | `infrastructure/docker/web.Dockerfile` (all 3 stages)                           |
| `postgres:16-alpine` | `sha256:e7642ac3e515e24afb33f63eb6a21f3326e4c0ae6110129f5ef206ee48502c93` | `docker-compose.yml`, `backend.yml`                                             |
| `redis:7.4-alpine`   | `sha256:7f7d30b7fdd09467bac58198a1f166dd69789d348d4fe859cccb20e0cf287fbe` | `docker-compose.yml`, `backend.yml`                                             |
| `chainguard/minio`   | `sha256:e8f093ed06f689c29bc6eb714971b0ccbf9134b564a8dea129df3d7acfad55ab` | `docker-compose.yml` (`minio`), `backend.yml` (`minio-ci`)                      |

## 3. Application & Infrastructure Security Controls

| Control                                                  | Verification Evidence                                                                                                             | Status   |
| -------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------- | -------- |
| Argon2id hashing + HTTP-only cookies (no `localStorage`) | Pytest + Playwright                                                                                                               | **PASS** |
| CSRF header (`X-Requested-With: VLSI-Studio`)            | Pytest + live Compose E2E                                                                                                         | **PASS** |
| Cross-tenant RBAC isolation (API + UI)                   | Pytest (`403`) + Playwright User B rejection (`403`)                                                                              | **PASS** |
| Authenticated WebSockets + `Origin` check                | Pytest + code review (`apps/api/app/routes/ws.py`)                                                                                | **PASS** |
| Path traversal & server-generated storage keys           | Pytest (`400` on `../`, `/etc/passwd`, drive letters, null bytes)                                                                 | **PASS** |
| Upload size & empty file enforcement                     | Pytest (`400` empty, `413` oversized)                                                                                             | **PASS** |
| Command injection & task allowlist                       | Pytest (`config_json={"command":"whoami"}` → `400`)                                                                               | **PASS** |
| Credential redaction (incl. JSON-quoted secrets)         | Pytest (`test_reference_task.py`, `Authorization: Bearer`, JSON-quoted keys)                                                      | **PASS** |
| Invalid job transitions & worker terminal-write guard    | Pytest (`409` on `SUCCESS → CANCELLED`) + `routes/workers.py`                                                                     | **PASS** |
| Mandatory Redis authentication (`requirepass`)           | `docker-compose.yml` empty-password guard + `Infrastructure CI` Step 5 `NOAUTH` assertion                                         | **PASS** |
| Hardened Docker container isolation (runtime)            | `Infrastructure CI` Step 7 `docker inspect` (`uid=10001`, `none`, `ro`, `ALL`, `no-new-privileges`, `pids=64`, `256m`, `0.5 cpu`) | **PASS** |
| Immutable sealed revisions (PostgreSQL trigger)          | `Backend CI` Step 7 (`UPDATE`/`DELETE` rejected) + `Infrastructure CI` Step 6 `409`                                               | **PASS** |
| Secret & dangerous-pattern scan (195 tracked files)      | Trivy `fs` (`secret` scanner) in `Security CI` + prior static scan (0 secrets/eval/shell=True)                                    | **PASS** |

## 4. Non-Blocking Security Backlog (Deferred to M2 / Pre-Production)

- **HIGH (pre-production):** Add `FOR UPDATE` / atomic conditional `UPDATE ... WHERE revoked_at IS NULL` and replay-chain revocation on `/auth/refresh` (`apps/api/app/routes/auth.py:143-183`).
- **MEDIUM:** Extend `validate_production_safety()` (`apps/api/app/config.py:82-101`) to cover `env == "staging"`, `s3_access_key="minioadmin"`, `s3_use_ssl=False`, `localhost` in `cors_origins`/`trusted_hosts`, default/empty `redis_url` password, and `reference_execution_mode="restricted_local"`.
- **MEDIUM:** Authenticate `/api/v1/metrics` (`routes/health.py:90`) and gate OpenAPI/Swagger endpoints in production (`main.py:94-96`); add rate limiting on `/auth/*`.
- **MEDIUM:** Audit `apps/api/requirements-dev.lock` in `Security CI` and move `pip_api`/`pip_audit`/`tomli`/`tomli_w` out of runtime `apps/api/requirements.lock`.
- **MEDIUM:** Pin remaining mutable `@v4` action tags in `frontend.yml` (`12,13,16`) and `infrastructure.yml` (`upload-artifact@v4`), and exact-pin `pip-audit` version in `security.yml:30`.
- **LOW:** Pin `corepack@<version>` instead of `corepack@latest` in `web.Dockerfile` `deps`/`builder` stages; scope `POST /workers/recover` by org/admin; move Compose `cloud-worker` to Docker-isolated execution when a secure broker/agent socket pattern is enabled; note `ignore-unfixed: true` excludes upstream-unfixed container CVEs by design.
- **Note on deprecation warnings:** `eslint@9.39.5` (ESLint 10 deferred to M2), `whatwg-encoding@3.1.1` (transitive test dep), `StarletteDeprecationWarning` (`httpx2`), and GitHub Actions Node 20 deprecation warnings.
