# PostgreSQL Infrastructure and XHS Publisher MVP Design

**Status:** Proposed — review the confirmation checklist before implementation  
**Date:** 2026-08-04

## 1. Goal

Move omni-media-agent from an SQLite/Mock publishing demo toward a locally operable MVP by:

1. tracking PostgreSQL as a reproducible project dependency with Docker Compose;
2. storing XHS account credentials and Playwright sessions encrypted in PostgreSQL;
3. providing a human-assisted “re-login” flow that refreshes cookies;
4. publishing idempotent XHS image-and-text notes through Playwright.

The MVP supports titles, body text, tags, and 1–9 images. Video publishing, metrics collection, fully unattended login, Redis/Celery, and production container deployment are out of scope.

## 2. Confirmed Decisions

- Use Playwright browser automation rather than an official or third-party XHS API.
- Docker Compose manages infrastructure only; API, worker, web console, and headed browsers run on the host.
- Store credentials and Playwright `storage_state` in PostgreSQL, encrypted at the application layer.
- Re-login is human-assisted: one click opens a headed browser; the user completes QR/SMS/captcha verification; the system detects success and stores the refreshed session.
- Implement image-and-text notes first. `fetch_metrics()` remains unsupported in this milestone.

## 3. Infrastructure

Create `compose.yaml` with one `postgres:16-alpine` service, a named persistent volume, port `${POSTGRES_PORT:-5432}`, and a `pg_isready` health check. Compose reads database name, user, and password from `.env`; `.env.example` contains non-secret local defaults and a PostgreSQL `DATABASE_URL` example.

Add `psycopg[binary]` for SQLAlchemy and Alembic for versioned schema changes. SQLite remains the isolated unit-test backend. Application startup may still call `init_db()` temporarily, but PostgreSQL setup documentation and normal development use migrations.

No Redis, object storage, browser container, or Compose-managed application services are added.

## 4. Data Model and Encryption

Add an `AccountCredentialRow` keyed by `account_name` with:

- `platform`, `login_identifier_encrypted`, `password_encrypted`;
- `storage_state_encrypted` containing the full Playwright JSON state;
- `session_status` (`missing`, `valid`, `expired`, `login_in_progress`, `error`);
- `session_updated_at`, `last_login_error`, `created_at`, and `updated_at`.

Add an `InteractiveLoginRow` with a generated login ID, account name, status, timestamps, and sanitized error text. Only one active login is allowed per account.

Encryption uses Fernet from `cryptography` with `OMNI_CREDENTIAL_KEY`. The key is injected through the environment and never stored in PostgreSQL or Git. API responses expose only masked login identifiers and session metadata. Password storage is optional; the MVP never needs to reveal or automatically submit a stored password unless explicitly enabled later.

Existing `configs/accounts.yaml` remains the source for scheduling and content style. Credentials are joined by `account_name`; migrating all account configuration into PostgreSQL is deferred.

## 5. Interactive Re-login

The API exposes:

- `POST /accounts/{name}/xhs/login` → returns `login_id`;
- `GET /accounts/{name}/xhs/login/{login_id}` → returns status;
- `POST /accounts/{name}/credentials` → creates or updates encrypted login data without returning secrets.

The login service launches Chromium in headed mode on the API host, navigates to the XHS creator login page, optionally pre-fills the login identifier, and waits up to five minutes. On successful creator-page authentication it captures `storage_state`, encrypts it, marks the session valid, and closes the browser. Timeout, cancellation, or browser failure leaves the previous valid session untouched.

The Accounts page adds credential/session status, last refresh time, and a “重新登录” action. It polls the login status and explains that QR, SMS, captcha, and risk-control challenges require user interaction.

This flow is intended for local desktop operation. Remote/headless server login is not supported by the MVP.

## 6. XHS Publishing Flow

`XhsAdapter` receives `account_name` through construction, while retaining the existing `publish(draft, job_id)` protocol. `get_adapter()` must therefore resolve adapters per platform and account rather than caching one global XHS instance.

Publishing performs these steps:

1. Query `PublishRecordRow` by `job_id`; return its result if already published.
2. Load and decrypt the account session; raise a session-expired error if unavailable.
3. Validate 1–9 HTTPS image URLs and download them into a temporary directory. Each request has a 30-second timeout; each image must be JPEG, PNG, or WebP and at most 20 MiB; the whole draft is limited to 100 MiB. Tests may use loopback HTTP URLs, but runtime publishing rejects non-HTTPS remote URLs.
4. Create a temporary Playwright context from `storage_state` and open the creator publishing page.
5. Upload images, fill title/body/tags, and submit the note.
6. Confirm success from a stable success signal and capture the note ID or canonical URL when available.
7. Persist the publish record before returning success; always clean up browser and temporary files.

XHS page selectors and browser operations live in a focused page-object module. Domain orchestration, downloads, encryption, and database access remain separate and unit-testable.

If submission was clicked but success cannot be confirmed, return an “unknown outcome” error and prohibit automatic retry to avoid duplicate posts. Idempotency is database-backed and survives process restarts.

## 7. Errors and State Transitions

Typed adapter errors distinguish:

- missing/expired session → mark credentials `expired`, move the job to `FAILED`, prompt re-login;
- invalid draft or image → permanent `FAILED`, no retry;
- image network failure before submission → retryable in a later milestone;
- selector/page change → `FAILED` with a sanitized diagnostic;
- platform rejection or risk control → `FAILED`, no automatic repeat;
- unknown result after submission → `ALERT` for manual reconciliation, never automatic republish.

Secrets, cookies, authorization headers, and raw browser state must not appear in logs, API errors, or persisted job errors.

## 8. Testing and Verification

- Unit tests cover encryption round trips, wrong-key failures, masking, credential CRUD, account-scoped adapter resolution, image validation, and error mapping.
- API tests cover credential redaction, login concurrency, status polling, unknown accounts, and timeout behavior.
- Publisher tests use a local fake HTTP image source and a fake page driver behind the page-object boundary; they verify field mapping, cleanup, and database idempotency without contacting XHS.
- A PostgreSQL integration test verifies migrations and persistence through Compose when explicitly enabled.
- A manual smoke-test checklist covers QR login, cookie refresh, one private/test note publication, repeated `job_id`, expired session, and interrupted publication.

Automated tests must never connect to the real XHS service or require real credentials.

## 9. Security and Compliance

This automation may violate platform terms or trigger account controls. Use a dedicated test account, conservative frequency, and human review. The system does not bypass captcha, SMS, QR verification, or risk controls. Browser automation stops and reports the challenge.

Database encryption protects values at rest but does not protect a compromised application host that also has `OMNI_CREDENTIAL_KEY`. Production key management and rotation are deferred but the encrypted-field format will include a version prefix to permit future rotation.

## 10. Confirmation Checklist

Approve or edit these choices before implementation:

- [ ] PostgreSQL version is `16-alpine`, exposed on local port 5432 by default.
- [ ] Alembic becomes the authoritative schema migration mechanism.
- [ ] Fernet with one environment-provided `OMNI_CREDENTIAL_KEY` is acceptable for the MVP.
- [ ] Account scheduling/content configuration stays in YAML; only credentials and sessions move to PostgreSQL.
- [ ] Password is optional encrypted metadata; login remains human-assisted and never attempts captcha/risk-control bypass.
- [ ] Headed re-login is supported only where the API process can open a local browser window.
- [ ] Login timeout is five minutes and an unsuccessful login never overwrites the last valid session.
- [ ] XHS MVP accepts 1–9 HTTPS JPEG/PNG/WebP images, with a 30-second request timeout, 20 MiB per-image limit, and 100 MiB total limit.
- [ ] A post-submit unknown outcome must not be retried automatically.
- [ ] Real XHS end-to-end validation is a manual test with a dedicated account; CI uses fakes only.
- [ ] `fetch_metrics()`, video notes, remote browser service, automatic retry/backoff, and full account migration are deferred.

Implementation starts only after this checklist is approved or amended.
