# Task 8 Report: Integration Verification and Operator Documentation

## Delivered

- Added `tests/integration/test_postgres_migrations.py`, an opt-in PostgreSQL
  migration test. When `POSTGRES_TEST_URL` is present, it upgrades Alembic to
  `20260804_0006` and verifies the XHS MVP tables, publish-claim columns, and
  uniqueness indexes.
- Added `docs/xhs-mvp-smoke-test.md`, the manual-only workflow for a dedicated
  XHS test account. It covers credential storage, headed QR/SMS login,
  encrypted-value inspection, session refresh and expiry, one-to-nine-image
  publishing, repeated-job idempotency, interruption-to-`ALERT`, and
  non-destructive Compose cleanup.
- Added the exact root and frontend README startup commands requested for the
  local PostgreSQL/XHS workflow.

## TDD and Validation Evidence

The migration implementation (including revisions `20260804_0004` through
`20260804_0006`) already existed before this Task 8 integration test was added.
The test was therefore introduced as the consumer contract and its opt-in path
was verified to skip without a PostgreSQL URL; it could not be driven through a
real PostgreSQL red/green cycle because the local Docker daemon is unavailable.

| Check | Result |
| --- | --- |
| `POSTGRES_TEST_URL='' .venv/bin/python -m pytest tests/integration/test_postgres_migrations.py -v` | 1 skipped, as designed |
| `.venv/bin/python -m pytest -q` | 97 passed, 1 skipped, 1 existing dependency deprecation warning |
| `.venv/bin/alembic heads` | `20260804_0006 (head)` |
| `docker compose config --quiet` | passed |
| `docker compose up -d postgres` / `docker compose ps` | blocked: `Cannot connect to the Docker daemon at unix:///Users/xu.wang/.docker/run/docker.sock. Is the docker daemon running?` |
| `POSTGRES_TEST_URL=... pytest tests/integration/test_postgres_migrations.py -v` | not run: Docker PostgreSQL unavailable |
| `.venv/bin/alembic current` | not run successfully: default SQLite URL failed with `sqlite3.OperationalError: unable to open database file`; no PostgreSQL service was available |
| `cd apps/web && npm test` | 1 file / 8 tests passed |
| `cd apps/web && npm run lint` | 9 existing errors, all outside Task 8 (`use-mobile.ts`, `Dashboard.tsx`, and `Review.tsx`) |
| `cd apps/web && npm run build` | passed; Vite reported its existing >500 kB chunk-size advisory |
| Secret-pattern scan required by Task 8 | inspected matches in `apps/web/package-lock.json`; all are dependency package names/URLs, not secret values |

## Deferred / Operator Actions

- Start Docker Desktop (or another Docker daemon) and rerun the PostgreSQL
  integration command from the Task 8 brief before release.
- The manual smoke run deliberately has not been performed: it requires explicit
  operator credentials and a dedicated XHS test account. No browser login was
  launched and no platform note was published during this task.
- Final triage should retain the known nine frontend lint diagnostics and the
  deferred UI coverage/404-state polish; neither was changed in Task 8.

## Fix Round 1

- Hardened the PostgreSQL migration test so it rejects non-PostgreSQL URLs and
  database names not ending in `_test`, creates a unique
  `omni_test_<uuid>` schema, proves it starts empty, confines Alembic's
  `search_path` to that schema, inspects tables/columns/indexes/head there, and
  drops only that exact validated schema in `finally`. It never resets or drops
  `public` or the database.
- Added executable unit coverage for the production-URL guard and the
  SQLAlchemy URL to Alembic ConfigParser round-trip. The live test exposed the
  need to escape percent encoding for Alembic interpolation; the focused live
  rerun passed after that fix.
- Documented dedicated `omni_media_test` creation/use, a narrow psql expiry
  transaction with an exact account/platform predicate and `UPDATE 1` /
  rollback gate, boolean-only encrypted-storage checks, and the interrupted
  publication procedure with the API kept running and no retry/manual
  reconciliation.

### Fix-round evidence

| Check | Result |
| --- | --- |
| Initial `POSTGRES_TEST_URL='' .venv/bin/python -m pytest tests/integration/test_postgres_migrations.py -v` | expected RED: 2 failed (`NameError` for missing guard/schema URL helpers), 1 skipped |
| Focused no-URL rerun | 2 passed, 1 skipped |
| `.venv/bin/python -m pytest -q` | 99 passed, 1 skipped, 1 existing Starlette dependency deprecation warning |
| `docker compose config --quiet` | passed |
| Default `docker compose up -d postgres` | blocked because host port 5432 was already in use |
| `POSTGRES_PORT=55432 docker compose up -d postgres` and `pg_isready` | service started; `/var/run/postgresql:5432 - accepting connections` |
| Create `omni_media_test`, then run focused test against `localhost:55432` | first live run exposed Alembic percent-interpolation failure; after the config round-trip fix, 3 passed |
| `POSTGRES_PORT=55432 docker compose stop postgres` | stopped cleanly; named volume retained |
| `cd apps/web && npm test` | 1 file / 8 tests passed |
| `cd apps/web && npm run lint` | 9 pre-existing errors in `use-mobile.ts`, `Dashboard.tsx`, and `Review.tsx`; unchanged in this documentation/test fix |
| `cd apps/web && npm run build` | passed; existing >500 kB chunk advisory remains |
| Requirement-focused `rg` over both READMEs, smoke runbook, and migration test | passed; confirmed dedicated test DB, scoped SQL, interruption/ALERT, and schema guard terms |

## Fix Round 2

- Replaced the unsafe instruction to terminate a separate publishing process
  after platform submission. Terminating that process prevents
  `XhsAdapter.publish()` from catching `XhsPublishUnknownError` and persisting
  the durable `ALERT` state, so it can leave a job at `PUBLISHING` instead.
- The runbook now directs operators/developers to the repository's controlled
  adapter regression test. Its fake page driver marks the simulated submit as
  attempted and raises `XhsPublishUnknownError`; the adapter and pipeline stay
  alive to persist `ALERT`, avoid a publish record, and return only the safe
  manual-reconciliation message. This test performs no real XHS login,
  browser launch, network request, or platform publication.
- The manual smoke remains unperformed because no explicit dedicated XHS test
  account credentials were supplied.

### Fix-round evidence

| Check | Result |
| --- | --- |
| `.venv/bin/python -m pytest tests/test_xhs_adapter.py::test_unknown_outcome_is_not_persisted_as_success_and_alerts_pipeline -v` | passed: 1 passed; controlled post-submit unknown fault persisted `ALERT` without a publish record |
| `.venv/bin/python -m pytest tests/test_xhs_adapter.py tests/test_xhs_page.py -v` | passed: 35 passed |
| `.venv/bin/python -m pytest -q` | passed: 99 passed, 1 skipped; 1 existing Starlette/httpx deprecation warning |
| Runbook-focused `rg` and `git diff --check` | passed: controlled fault command and safety constraints are present; no whitespace errors |

## Fix Round 3

- Corrected the controlled-fault regression so it starts with a `PENDING` job
  and invokes `node_publish()` exactly once. The injected adapter/page-driver
  path now owns the claim, attempts the simulated post-submit action, persists
  `ALERT`, and returns the safe error in that same pipeline attempt.
- This replaces the previous test arrangement, which called `adapter.publish()`
  before `node_publish()`. That pre-persisted `ALERT`, so the later pipeline
  call could not claim the job and did not prove the page driver or controlled
  post-submit fault flowed through `node_publish()`.
- Clarified the runbook: the regression starts no browser, API, or worker, and
  requires no process, browser, or network interruption.

### Fix-round evidence

| Check | Result |
| --- | --- |
| Mutation check: temporarily bypass `node_publish()` adapter call | expected RED: focused test failed because `driver.submit_attempted` was `False`; production code restored immediately |
| `.venv/bin/python -m pytest tests/test_xhs_adapter.py::test_unknown_outcome_is_not_persisted_as_success_and_alerts_pipeline -v` | GREEN: 1 passed |
| `.venv/bin/python -m pytest -q` | 99 passed, 1 skipped, 1 existing Starlette/httpx deprecation warning |
| Runbook-focused `rg` and `git diff --check` | passed: confirms no browser/API/worker start, no interruption, one `node_publish()` call from `PENDING`, and no whitespace errors |
