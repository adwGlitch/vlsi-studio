# End-to-End Tests (Playwright)

Run against a running local API (`scripts/run_local_api.py`) and web frontend (`pnpm dev` or `pnpm --filter @vlsi-studio/web start`):

```bash
pnpm dlx playwright install chromium
pnpm dlx playwright test
```

*Note: Interactive browser verification was performed via Chrome DevTools in M1 where Playwright binaries are not pre-installed.*
