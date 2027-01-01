# End-to-End Tests (Playwright)

Run against a running API and web frontend:

```powershell
# Optional env overrides (default to http://localhost:3000 and http://localhost:8000)
$env:E2E_BASE_URL="http://localhost:3000"
$env:E2E_API_URL="http://localhost:8000"
$env:E2E_SCREENSHOT_DIR="docs/engineering/screenshots"

pnpm exec playwright install chromium
pnpm exec playwright test --reporter=list
```

Covers registration, invalid login & malformed input checks, logout session invalidation, login, dashboard, project creation, revision creation, RTL file upload, `OPEN` revision job rejection, sealing, reference job execution, live logs, artifact download & exact `X-Content-SHA256` match, Monaco `Inspect` modal, Settings/PDK/Health checks, planned module honesty, second-user cross-tenant `403` isolation (project/file/artifact/job), and mobile (`390x844`) responsive drawer/overflow verification.
