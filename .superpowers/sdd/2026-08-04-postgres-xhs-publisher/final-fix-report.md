# Final Fix Report: PostgreSQL/XHS Publisher Review Wave

## Outcome

This wave resolves the six Important review blockers and records an explicit
resolution or deferral for each recorded minor follow-up. The code is handed
back for fresh review; it is not represented as production- or
platform-smoke-approved.

## Delivered fixes

| Area | Resolution | Commit |
| --- | --- | --- |
| XHS image SSRF | Each HTTPS host is DNS-validated before use, every redirect hop is checked, and the owned HTTP client connects only to the resulting pinned public IP addresses while retaining hostname TLS validation. Literal private/loopback addresses and DNS answers containing non-public addresses are rejected. | `0543b25` |
| Interrupted interactive login | A fresh `start()` atomically marks a stale active login timed out before creating a replacement. Execution/finalization also refuses to revive stale or terminal rows. | `619a4b5` |
| Host startup and CORS | `Settings` loads the current host-command directory's `.env` without overriding exported environment variables. FastAPI has an explicit local-origin CORS policy; Vite proxies `/api` to the local API by default. | `72b8b5a`, `dfb9242` |
| Alembic URL handling | Percent escaping is contained at the Alembic `ConfigParser` boundary, so callers keep ordinary SQLAlchemy URLs such as URLs containing `%40`. | `72b8b5a` |
| Approval error preservation | The API fallback error is used only when the publisher result has no explicit error. | `72b8b5a` |
| Console follow-ups | A missing credential now gives actionable guidance rather than indefinite loading; mobile state follows `MediaQueryList`; dashboard memoization and Review ref/state patterns are lint-clean; keyboard queue navigation is covered. | `dfb9242` |

## Regression and verification evidence

New focused tests were introduced before each affected implementation and
failed against the prior behavior (private/rebinding asset paths, stale active
login rows, host `.env`/CORS/Alembic URL behavior, missing-credential UI, and
mobile state). The following green checks were run after the fixes:

| Command | Result |
| --- | --- |
| `.venv/bin/python -m pytest tests/test_xhs_assets.py -q` | 20 passed |
| `.venv/bin/python -m pytest tests/test_interactive_login.py tests/test_account_credentials_api.py -q` | 21 passed |
| `.venv/bin/python -m pytest tests/test_config.py tests/test_api.py tests/test_xhs_adapter.py tests/integration/test_postgres_migrations.py -q` | 35 passed, 1 skipped |
| `cd apps/web && npm test` | 3 files, 11 tests passed |
| `cd apps/web && npm run lint` | passed |
| `cd apps/web && npm run build` | passed; Vite reported its non-failing >500 kB chunk-size advisory |
| `.venv/bin/python -m pytest -q` | 112 passed, 1 skipped, 1 existing Starlette/httpx deprecation warning |
| `.venv/bin/alembic heads` | `20260804_0006 (head)` |
| `docker compose config --quiet` | passed |

## Operator documentation

The root README, web README, and XHS smoke runbook now describe the automatic
host `.env` load, normal `npm run dev` proxy path, narrow direct-API CORS
configuration, and the versioned encrypted credential prefix
`v1:gAAAAA%` used by the runbook's boolean-only database inspection.

## Deferred scope

- No real XHS login, browser launch, or publication was performed. The manual
  smoke run requires an explicit operator-owned dedicated XHS test account and
  credentials.
- A dedicated durable-`ALERT` `state_json` regression remains a coverage
  follow-up; durable claim and controlled unknown-outcome tests already exist.
- Focused UI tests for XHS login polling terminal stop, success invalidation,
  and conflict handling remain a coverage follow-up. The prior 404 empty-state
  and full-lint findings are resolved in this wave.
