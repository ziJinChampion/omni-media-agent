# PostgreSQL Infrastructure and XHS Publisher MVP Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add reproducible PostgreSQL infrastructure, encrypted XHS credentials and sessions, human-assisted Playwright re-login, and idempotent XHS image-note publishing.

**Architecture:** Docker Compose owns PostgreSQL while Python services and headed Chromium run on the host. Credentials are encrypted behind a repository/service boundary; login and publishing use small Playwright page-driver interfaces so tests never contact XHS. The existing YAML remains the account configuration source and `account.name` joins it to stored credentials.

**Tech Stack:** Python 3.12, FastAPI, SQLAlchemy 2, Alembic, PostgreSQL 16, psycopg 3, cryptography/Fernet, Playwright, httpx, pytest, React 19, TypeScript, TanStack Query, Vitest, Testing Library.

## Global Constraints

- PostgreSQL is `postgres:16-alpine`, exposed on `${POSTGRES_PORT:-5432}` and managed as the only Compose service.
- SQLite remains the default isolated backend for unit tests; Alembic is authoritative for PostgreSQL schema changes.
- All credential fields and Playwright `storage_state` use versioned Fernet encryption with `OMNI_CREDENTIAL_KEY`; secrets never enter logs or API responses.
- Scheduling and content style stay in `configs/accounts.yaml`; credential rows join by `account_name`.
- Re-login is headed, human-assisted, local-only, and times out after 300 seconds without replacing a previous valid session.
- XHS notes contain 1–9 HTTPS JPEG/PNG/WebP images, maximum 20 MiB each and 100 MiB total, with 30-second download timeouts.
- Captcha, SMS, QR, and risk-control challenges are never bypassed.
- An unknown outcome after clicking submit becomes `ALERT` and is never automatically retried.
- `fetch_metrics()`, videos, Redis/Celery, remote browsers, automatic retry/backoff, and full account migration remain out of scope.

---

## File Map

- `compose.yaml`: PostgreSQL service, health check, and persistent volume.
- `alembic.ini`, `alembic/env.py`, `alembic/versions/20260804_0001_baseline.py`: versioned schema.
- `core/security/credentials.py`: versioned Fernet encryption and masking only.
- `core/accounts/credentials.py`: credential persistence and public DTO conversion.
- `core/accounts/login.py`: interactive-login state machine and background runner.
- `core/publishers/xhs_errors.py`: typed safe errors.
- `core/publishers/xhs_assets.py`: image validation/download/cleanup.
- `core/publishers/xhs_page.py`: Playwright page-driver boundary and real implementation.
- `core/publishers/xhs.py`: account-scoped orchestration and database idempotency.
- `apps/api/account_credentials.py`: credential and interactive-login routes.
- `apps/web/src/components/accounts/XhsSessionPanel.tsx`: credential status/edit/re-login UI.

### Task 1: PostgreSQL, Dependencies, and Alembic Baseline

**Files:**
- Create: `compose.yaml`
- Create: `alembic.ini`
- Create: `alembic/env.py`
- Create: `alembic/script.py.mako`
- Create: `alembic/versions/20260804_0001_baseline.py`
- Modify: `pyproject.toml`
- Modify: `.env.example`
- Modify: `core/config.py`
- Test: `tests/test_config.py`

**Interfaces:**
- Consumes: existing `Settings.database_url` and SQLAlchemy `Base.metadata`.
- Produces: `Settings.credential_key: str`, PostgreSQL runtime dependencies, and `alembic upgrade head` support.

- [ ] **Step 1: Write the failing settings test**

```python
def test_settings_reads_credential_key(monkeypatch):
    monkeypatch.setenv("OMNI_CREDENTIAL_KEY", "test-key")
    from core.config import Settings
    assert Settings().credential_key == "test-key"
```

- [ ] **Step 2: Verify the test fails for the missing field**

Run: `.venv/bin/python -m pytest tests/test_config.py::test_settings_reads_credential_key -v`  
Expected: FAIL with `AttributeError: 'Settings' object has no attribute 'credential_key'`.

- [ ] **Step 3: Add exact runtime dependencies and configuration**

Add `alembic>=1.13`, `cryptography>=43`, `playwright>=1.46`, and `psycopg[binary]>=3.2` to project dependencies. Add:

```python
credential_key: str = field(
    default_factory=lambda: os.environ.get("OMNI_CREDENTIAL_KEY", "")
)
```

Create `compose.yaml` with `postgres:16-alpine`, `${POSTGRES_DB:-omni_media}`, `${POSTGRES_USER:-omni}`, `${POSTGRES_PASSWORD:-omni_local}`, port `${POSTGRES_PORT:-5432}:5432`, volume `postgres_data:/var/lib/postgresql/data`, and `pg_isready -U $$POSTGRES_USER -d $$POSTGRES_DB`. Set `.env.example` to `DATABASE_URL=postgresql+psycopg://omni:omni_local@localhost:5432/omni_media` and include all four Postgres variables plus blank `OMNI_CREDENTIAL_KEY`.

Configure Alembic `env.py` to set `sqlalchemy.url` from `Settings().database_url` and `target_metadata = Base.metadata`. The baseline migration must create the existing `accounts`, `content_jobs`, and `publish_records` tables using the exact columns from `core/models/entities.py`.

Install the updated project before running Python verification:

```bash
.venv/bin/python -m pip install -e '.[dev]'
```

- [ ] **Step 4: Verify configuration and migration files**

Run: `.venv/bin/python -m pytest tests/test_config.py -v`  
Expected: PASS.  
Run: `docker compose config --quiet`  
Expected: exit 0.  
Run: `.venv/bin/python -m compileall alembic core`  
Expected: exit 0.

- [ ] **Step 5: Commit infrastructure baseline**

```bash
git add compose.yaml alembic.ini alembic pyproject.toml .env.example core/config.py tests/test_config.py
git commit -m "feat(infra): add postgres and alembic baseline"
```

### Task 2: Encrypted Credential Models and Repository

**Files:**
- Create: `core/security/__init__.py`
- Create: `core/security/credentials.py`
- Create: `core/accounts/__init__.py`
- Create: `core/accounts/credentials.py`
- Modify: `core/models/entities.py`
- Modify: `core/models/schemas.py`
- Create: `alembic/versions/20260804_0002_xhs_credentials.py`
- Test: `tests/test_credentials.py`

**Interfaces:**
- Consumes: `Settings.credential_key`, SQLAlchemy `Session`, `Platform`.
- Produces: `CredentialCipher.encrypt(value: str) -> str`, `CredentialCipher.decrypt(token: str) -> str`, `mask_identifier(value: str) -> str`, `CredentialRepository.upsert(account_name: str, platform: Platform, login_identifier: str, password: str | None = None, storage_state: dict | None = None) -> CredentialPublic`, `CredentialRepository.get_public(account_name: str) -> CredentialPublic | None`, and `CredentialRepository.get_secrets(account_name: str) -> CredentialSecrets | None`.

- [ ] **Step 1: Write failing encryption and repository tests**

```python
from cryptography.fernet import Fernet, InvalidToken

def test_cipher_round_trip_and_version_prefix():
    cipher = CredentialCipher(Fernet.generate_key().decode())
    token = cipher.encrypt("secret-value")
    assert token.startswith("v1:")
    assert cipher.decrypt(token) == "secret-value"
    assert "secret-value" not in token

def test_wrong_key_rejects_ciphertext():
    token = CredentialCipher(Fernet.generate_key().decode()).encrypt("secret")
    with pytest.raises(InvalidToken):
        CredentialCipher(Fernet.generate_key().decode()).decrypt(token)

def test_repository_never_returns_plaintext_in_public_dto(session):
    repo = CredentialRepository(session, CredentialCipher(Fernet.generate_key().decode()))
    repo.upsert("xhs-animal", Platform.XHS, "13800138000", "pw", None)
    public = repo.get_public("xhs-animal")
    assert public.login_identifier_masked == "138****8000"
    assert not hasattr(public, "password")
```

- [ ] **Step 2: Verify tests fail because the interfaces do not exist**

Run: `.venv/bin/python -m pytest tests/test_credentials.py -v`  
Expected: collection FAIL naming `core.security.credentials` or `CredentialRepository` as missing.

- [ ] **Step 3: Implement minimal encrypted storage**

Add `SessionStatus(str, Enum)` with `MISSING`, `VALID`, `EXPIRED`, `LOGIN_IN_PROGRESS`, `ERROR`; `CredentialPublic`; and `CredentialSecrets`. Add `AccountCredentialRow` keyed by `account_name` with encrypted text columns and timestamps. Implement masking so phone numbers become `138****8000`, emails keep the first two characters and domain, and other identifiers keep only first/last character.

`CredentialCipher` rejects an empty key with `CredentialConfigurationError`, accepts only `v1:` tokens, and delegates authentication failures to `InvalidToken`. `CredentialRepository.upsert()` encrypts non-null input and never clears an existing secret when an omitted value is passed. `get_secrets()` decrypts internally; its DTO must never be returned from FastAPI.

The migration creates `account_credentials` with a unique `account_name` and all fields specified by the approved design.

- [ ] **Step 4: Run credential tests and the existing suite**

Run: `.venv/bin/python -m pytest tests/test_credentials.py -v`  
Expected: PASS.  
Run: `.venv/bin/python -m pytest tests/test_schemas.py tests/test_mock_pipeline.py -v`  
Expected: PASS.

- [ ] **Step 5: Commit encrypted credential storage**

```bash
git add core/security core/accounts core/models/entities.py core/models/schemas.py alembic/versions/20260804_0002_xhs_credentials.py tests/test_credentials.py
git commit -m "feat(accounts): store encrypted xhs credentials"
```

### Task 3: Credential API with Secret Redaction

**Files:**
- Create: `apps/api/account_credentials.py`
- Modify: `apps/api/main.py`
- Modify: `apps/api/deps.py`
- Test: `tests/test_account_credentials_api.py`

**Interfaces:**
- Consumes: `CredentialRepository`, YAML account lookup, `get_db()`.
- Produces: `GET /accounts/{name}/credentials` and `POST /accounts/{name}/credentials`.

- [ ] **Step 1: Write failing API tests**

```python
def test_put_and_get_credentials_are_redacted(client, credential_key):
    response = client.post("/accounts/xhs-facts/credentials", json={
        "login_identifier": "13800138000",
        "password": "never-return-me",
    })
    assert response.status_code == 200
    assert response.json()["login_identifier_masked"] == "138****8000"
    assert "password" not in response.text
    fetched = client.get("/accounts/animal-facts/credentials")
    assert fetched.json() == response.json()

def test_credentials_reject_unknown_or_non_xhs_account(client):
    assert client.post("/accounts/nope/credentials", json={"login_identifier": "x"}).status_code == 404
    assert client.post("/accounts/animal-facts/credentials", json={"login_identifier": "x"}).status_code == 409
```

For the second test, add a dedicated `xhs-facts` account fixture rather than changing production YAML; `animal-facts` remains Mock and must produce 409.

- [ ] **Step 2: Verify endpoints fail with 404**

Run: `.venv/bin/python -m pytest tests/test_account_credentials_api.py -v`  
Expected: FAIL because both credential routes are absent.

- [ ] **Step 3: Implement request DTOs and routes**

Define `CredentialUpsertRequest(login_identifier: str, password: str | None = None)`. Resolve accounts through `load_account_configs(get_accounts_config_path())`, require `Platform.XHS`, construct the repository from an injected `CredentialCipher`, commit once, and return only `CredentialPublic.model_dump(mode="json")`. A missing credential GET returns 404. Add `get_credential_cipher()` to `deps.py` so tests can override the key without global state.

- [ ] **Step 4: Run API and regression tests**

Run: `.venv/bin/python -m pytest tests/test_account_credentials_api.py tests/test_api.py -v`  
Expected: PASS with no secret values in captured output.

- [ ] **Step 5: Commit credential endpoints**

```bash
git add apps/api/account_credentials.py apps/api/main.py apps/api/deps.py tests/test_account_credentials_api.py
git commit -m "feat(api): add xhs credential endpoints"
```

### Task 4: Human-assisted Playwright Re-login

**Files:**
- Create: `core/accounts/login.py`
- Create: `core/accounts/xhs_login_page.py`
- Modify: `core/models/entities.py`
- Modify: `core/models/schemas.py`
- Create: `alembic/versions/20260804_0003_interactive_logins.py`
- Modify: `apps/api/account_credentials.py`
- Modify: `apps/api/deps.py`
- Test: `tests/test_interactive_login.py`
- Test: `tests/test_account_credentials_api.py`

**Interfaces:**
- Consumes: `CredentialRepository`, Playwright sync API, `account_name`.
- Produces: `LoginStatus` enum, `XhsLoginDriver.run(login_identifier: str | None, timeout_seconds: int) -> dict`, `InteractiveLoginService(session_factory: Callable[[], Session], cipher: CredentialCipher, driver_factory: Callable[[], XhsLoginDriver], run_async: bool = True)`, `start(account_name: str) -> str`, `get(account_name: str, login_id: str) -> InteractiveLoginPublic`, login POST/GET routes.

- [ ] **Step 1: Write failing service tests using a fake driver**

```python
class SuccessfulLoginDriver:
    def run(self, login_identifier, timeout_seconds):
        assert timeout_seconds == 300
        return {"cookies": [{"name": "a", "value": "b", "domain": ".xiaohongshu.com", "path": "/"}], "origins": []}

def test_successful_login_encrypts_new_state(session_factory, cipher, repo):
    service = InteractiveLoginService(session_factory, cipher, lambda: SuccessfulLoginDriver(), run_async=False)
    login_id = service.start("xhs-facts")
    assert service.get("xhs-facts", login_id).status is LoginStatus.SUCCEEDED
    assert repo.get_secrets("xhs-facts").storage_state["cookies"][0]["name"] == "a"

def test_failed_login_preserves_previous_state(session_factory, cipher, repo):
    repo.update_session("xhs-facts", {"cookies": [{"name": "old"}], "origins": []})
    service = InteractiveLoginService(session_factory, cipher, lambda: TimeoutLoginDriver(), run_async=False)
    login_id = service.start("xhs-facts")
    assert service.get("xhs-facts", login_id).status is LoginStatus.TIMED_OUT
    assert repo.get_secrets("xhs-facts").storage_state["cookies"][0]["name"] == "old"
```

Add tests that a second active login raises `LoginAlreadyRunningError`, errors are sanitized, and API POST returns 202 plus a pollable `login_id`.

- [ ] **Step 2: Verify login tests fail for missing service**

Run: `.venv/bin/python -m pytest tests/test_interactive_login.py tests/test_account_credentials_api.py -v`  
Expected: collection or endpoint FAIL because login interfaces are absent.

- [ ] **Step 3: Implement the login state machine and real driver**

Add `InteractiveLoginRow(id, account_name, status, error, created_at, updated_at, finished_at)` and statuses `PENDING`, `WAITING_FOR_USER`, `SUCCEEDED`, `FAILED`, `TIMED_OUT`. The service creates and commits `PENDING`, rejects another active row, then runs `_execute(login_id)` in a daemon `threading.Thread`; `run_async=False` executes inline only in tests. Every public operation and the background thread obtain and close their own session from `session_factory`; no request-scoped session crosses thread boundaries.

`PlaywrightXhsLoginDriver` launches `chromium.launch(headless=False)`, opens `https://creator.xiaohongshu.com/`, waits until the URL is within the authenticated creator area, and returns `context.storage_state()`. It never automates captcha/SMS/QR. Always close context and browser in `finally`.

Expose `POST /accounts/{name}/xhs/login` returning HTTP 202 and `GET /accounts/{name}/xhs/login/{login_id}`. Map an active-login conflict to 409 and timeout to the pollable terminal status, not an HTTP error.

- [ ] **Step 4: Run service/API tests**

Run: `.venv/bin/python -m pytest tests/test_interactive_login.py tests/test_account_credentials_api.py -v`  
Expected: PASS without launching a real browser.

- [ ] **Step 5: Commit interactive login**

```bash
git add core/accounts/login.py core/accounts/xhs_login_page.py core/models/entities.py core/models/schemas.py alembic/versions/20260804_0003_interactive_logins.py apps/api/account_credentials.py apps/api/deps.py tests/test_interactive_login.py tests/test_account_credentials_api.py
git commit -m "feat(accounts): add interactive xhs relogin"
```

### Task 5: XHS Assets, Page Driver, and Safe Errors

**Files:**
- Create: `core/publishers/xhs_errors.py`
- Create: `core/publishers/xhs_assets.py`
- Create: `core/publishers/xhs_page.py`
- Test: `tests/test_xhs_assets.py`
- Test: `tests/test_xhs_page.py`

**Interfaces:**
- Produces: `XhsPublishError.safe_message`, subclasses `XhsSessionExpiredError`, `XhsDraftValidationError`, `XhsAssetDownloadError`, `XhsPageChangedError`, `XhsPublishRejectedError`, `XhsPublishUnknownError`; `download_images(urls: list[str], target: Path, client: httpx.Client | None = None) -> list[Path]`; `XhsPageDriver.publish(storage_state: dict, draft: DraftContent, image_paths: list[Path]) -> str`.

- [ ] **Step 1: Write failing asset boundary tests**

```python
def test_download_images_rejects_invalid_count(tmp_path):
    with pytest.raises(XhsDraftValidationError, match="1–9"):
        download_images([], tmp_path)

def test_download_images_rejects_non_https_remote_url(tmp_path):
    with pytest.raises(XhsDraftValidationError, match="HTTPS"):
        download_images(["http://example.com/a.jpg"], tmp_path)

def test_download_images_accepts_loopback_jpeg(tmp_path, image_server):
    paths = download_images([f"{image_server}/a.jpg"], tmp_path)
    assert len(paths) == 1 and paths[0].read_bytes().startswith(b"\xff\xd8")
```

Add independent tests for unsupported MIME, 20 MiB per-image overflow, 100 MiB total overflow, 30-second client timeout configuration, partial-file cleanup, and safe error messages that exclude URLs containing query tokens.

- [ ] **Step 2: Verify tests fail for missing modules**

Run: `.venv/bin/python -m pytest tests/test_xhs_assets.py tests/test_xhs_page.py -v`  
Expected: collection FAIL for missing XHS asset/page modules.

- [ ] **Step 3: Implement downloader and page-driver boundary**

Stream downloads with `httpx.Client(timeout=30, follow_redirects=True)`, validate scheme/loopback exception, content type and magic bytes, stop once limits are exceeded, and name files by index plus detected suffix. Never include complete source URLs in raised messages.

Define a `Protocol` for `XhsPageDriver`. Implement `PlaywrightXhsPageDriver` with selectors grouped in a frozen `XhsSelectors` dataclass. It creates a context from the supplied state, verifies the creator URL after navigation, uploads all paths, fills title and combined `body + tags`, clicks submit once, and returns the extracted note ID/canonical URL. Missing selectors raise `XhsPageChangedError`; login redirect raises `XhsSessionExpiredError`; failure banners raise `XhsPublishRejectedError`; post-click timeout raises `XhsPublishUnknownError`. Browser cleanup is unconditional.

- [ ] **Step 4: Verify focused tests**

Run: `.venv/bin/python -m pytest tests/test_xhs_assets.py tests/test_xhs_page.py -v`  
Expected: PASS; tests use fake pages/local HTTP only.

- [ ] **Step 5: Commit publishing primitives**

```bash
git add core/publishers/xhs_errors.py core/publishers/xhs_assets.py core/publishers/xhs_page.py tests/test_xhs_assets.py tests/test_xhs_page.py
git commit -m "feat(xhs): add publish browser primitives"
```

### Task 6: Account-scoped, Idempotent XHS Adapter Integration

**Files:**
- Modify: `core/publishers/xhs.py`
- Modify: `core/publishers/base.py`
- Modify: `core/agents/nodes.py`
- Modify: `core/agents/graph.py`
- Modify: `apps/api/main.py`
- Modify: `core/models/entities.py`
- Create: `alembic/versions/20260804_0004_publish_job_unique.py`
- Test: `tests/test_xhs_adapter.py`
- Modify: `tests/test_mock_pipeline.py`

**Interfaces:**
- Consumes: `CredentialRepository`, `XhsPageDriver`, `download_images`, `PublishRecordRow`.
- Produces: `XhsAdapter(account_name: str, session_factory: Callable[[], Session] = get_session, page_driver: XhsPageDriver | None = None)`, `get_adapter(platform: Platform, account_name: str | None = None) -> PublisherAdapter`.

- [ ] **Step 1: Write failing adapter tests**

```python
def test_xhs_adapter_is_account_scoped():
    first = get_adapter(Platform.XHS, "xhs-a")
    second = get_adapter(Platform.XHS, "xhs-b")
    assert first is not second

def test_existing_publish_record_skips_browser(session_factory, seeded_credentials):
    seed_publish_record(job_id="job-1", post_id="note-1")
    driver = RecordingPageDriver()
    result = XhsAdapter("xhs-a", session_factory, driver).publish(draft(), "job-1")
    assert result.platform_post_id == "note-1"
    assert driver.calls == []

def test_unknown_outcome_is_not_persisted_as_success(session_factory, seeded_credentials):
    driver = RaisingPageDriver(XhsPublishUnknownError("result unknown"))
    with pytest.raises(XhsPublishUnknownError):
        XhsAdapter("xhs-a", session_factory, driver).publish(draft(), "job-2")
    assert publish_records("job-2") == []
```

Also test expired-session status update, successful record insertion, single insertion across repeated calls, and temporary-directory cleanup.

- [ ] **Step 2: Verify tests fail against the placeholder adapter**

Run: `.venv/bin/python -m pytest tests/test_xhs_adapter.py -v`  
Expected: FAIL because `XhsAdapter` lacks dependencies and raises `NotImplementedError`.

- [ ] **Step 3: Implement adapter and pipeline error mapping**

Cache Mock/Douyin adapters by platform, but cache XHS adapters by `(Platform.XHS, account_name)`. Require `account_name` for XHS. Change `node_publish` to call `get_adapter(account.platform, account.name)`.

Make `PublishRecordRow.job_id` unique in the ORM and migration so idempotency is enforced under concurrent processes. `XhsAdapter.publish()` checks `PublishRecordRow`, decrypts session state, downloads assets inside `TemporaryDirectory`, invokes the page driver, inserts one publish record, and returns `PublishResult`. If a concurrent insert wins, catch `IntegrityError`, roll back, reload that record, and return it. On `XhsSessionExpiredError`, mark the credential expired. On `XhsPublishUnknownError`, let `node_publish` return `status=JobStatus.ALERT`; all other safe adapter errors return `FAILED`. Update `run_job()` and approval logic to insert `PublishRecordRow` only when no record exists, preventing double inserts because XHS persists before returning.

- [ ] **Step 4: Run adapter and pipeline regression tests**

Run: `.venv/bin/python -m pytest tests/test_xhs_adapter.py tests/test_mock_pipeline.py tests/test_api.py -v`  
Expected: PASS; Mock behavior remains unchanged.

- [ ] **Step 5: Commit XHS adapter integration**

```bash
git add core/publishers/xhs.py core/publishers/base.py core/agents/nodes.py core/agents/graph.py core/models/entities.py alembic/versions/20260804_0004_publish_job_unique.py apps/api/main.py tests/test_xhs_adapter.py tests/test_mock_pipeline.py
git commit -m "feat(xhs): publish idempotent image notes"
```

### Task 7: Accounts Console Credential and Re-login UI

**Files:**
- Modify: `apps/web/package.json`
- Create: `apps/web/src/test/setup.ts`
- Create: `apps/web/src/test/server.ts`
- Create: `apps/web/src/test/render.tsx`
- Modify: `apps/web/vite.config.ts`
- Modify: `apps/web/src/lib/types.ts`
- Modify: `apps/web/src/lib/api.ts`
- Modify: `apps/web/src/lib/hooks.ts`
- Create: `apps/web/src/components/accounts/XhsSessionPanel.tsx`
- Modify: `apps/web/src/components/accounts/AccountDrawer.tsx`
- Test: `apps/web/src/components/accounts/XhsSessionPanel.test.tsx`

**Interfaces:**
- Consumes: credential GET/PUT and login POST/status APIs.
- Produces: `CredentialPublic`, `InteractiveLoginPublic`, strict API functions and React Query hooks, `XhsSessionPanel({ accountName }: { accountName: string })`.

- [ ] **Step 1: Add Vitest setup and write the failing UI test**

Add `vitest`, `jsdom`, `@testing-library/react`, `@testing-library/jest-dom`, `@testing-library/user-event`, and `msw` as dev dependencies, a `test` script of `vitest run`, and Vite test config using `jsdom` plus `src/test/setup.ts`. `server.ts` exports `setupServer()`, `setup.ts` starts/resets/stops it, and `render.tsx` exports `renderWithQueryClient()` using a retry-disabled `QueryClientProvider`.

```tsx
it('starts relogin and displays waiting state', async () => {
  server.use(
    http.post('/api/accounts/xhs-facts/xhs/login', () => HttpResponse.json({ login_id: 'login-1' }, { status: 202 })),
    http.get('/api/accounts/xhs-facts/xhs/login/login-1', () => HttpResponse.json({
      login_id: 'login-1', account_name: 'xhs-facts', status: 'waiting_for_user', error: null,
    })),
  );
  renderWithQueryClient(<XhsSessionPanel accountName="xhs-facts" />);
  await userEvent.click(await screen.findByRole('button', { name: '重新登录' }));
  expect(await screen.findByText('等待扫码或验证')).toBeInTheDocument();
});
```

Add tests that password inputs never re-render stored values, saving displays the masked identifier, timeout preserves the previous “last refreshed” metadata, and Mock/Douyin drawers do not render the panel.

- [ ] **Step 2: Verify the component test fails**

Run: `cd apps/web && npm test -- XhsSessionPanel.test.tsx`  
Expected: FAIL because `XhsSessionPanel` and API types do not exist.

- [ ] **Step 3: Implement strict credential/login API and UI**

Define exact types matching backend DTOs. Credential operations must call `request()` directly and must not fall back to browser Mock data, because pretending a credential write succeeded is unsafe. Add query keys per account, poll an active login every two seconds, stop polling on terminal status, and invalidate credential status after success.

Render the panel only for `account.platform === 'xhs'` in `AccountDrawer`. Show masked identifier, session badge, refresh timestamp, editable identifier/password fields, Save, and Re-login. Explain that the user must complete QR/SMS/captcha in the opened browser. Disable duplicate login clicks while active and surface 409/API errors through `sonner`.

- [ ] **Step 4: Run UI tests, lint, and build**

Run: `cd apps/web && npm test -- XhsSessionPanel.test.tsx`  
Expected: PASS.  
Run: `cd apps/web && npm run lint`  
Expected: PASS.  
Run: `cd apps/web && npm run build`  
Expected: PASS.

- [ ] **Step 5: Commit the account-session UI**

```bash
git add apps/web/package.json apps/web/package-lock.json apps/web/vite.config.ts apps/web/src/test apps/web/src/lib/types.ts apps/web/src/lib/api.ts apps/web/src/lib/hooks.ts apps/web/src/components/accounts/XhsSessionPanel.tsx apps/web/src/components/accounts/XhsSessionPanel.test.tsx apps/web/src/components/accounts/AccountDrawer.tsx
git commit -m "feat(web): manage xhs login sessions"
```

### Task 8: Integration Verification and Operator Documentation

**Files:**
- Create: `tests/integration/test_postgres_migrations.py`
- Create: `docs/xhs-mvp-smoke-test.md`
- Modify: `README.md`
- Modify: `apps/web/README.md`

**Interfaces:**
- Consumes: Compose, Alembic, API, headed login, and XHS adapter delivered by Tasks 1–7.
- Produces: opt-in PostgreSQL verification and an exact manual operator runbook.

- [ ] **Step 1: Write the opt-in migration test**

```python
@pytest.mark.skipif(not os.getenv("POSTGRES_TEST_URL"), reason="set POSTGRES_TEST_URL")
def test_alembic_upgrade_creates_xhs_tables():
    env = {**os.environ, "DATABASE_URL": os.environ["POSTGRES_TEST_URL"]}
    subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"], env=env, check=True)
    engine = create_engine(env["DATABASE_URL"])
    assert {"accounts", "content_jobs", "publish_records", "account_credentials", "interactive_logins"} <= set(inspect(engine).get_table_names())
```

- [ ] **Step 2: Run the default suite and confirm the integration test skips cleanly**

Run: `.venv/bin/python -m pytest -q`  
Expected: all unit/API tests PASS and the PostgreSQL test reports one SKIP when `POSTGRES_TEST_URL` is absent.

- [ ] **Step 3: Document exact local and manual workflows**

README commands must include:

```bash
cp .env.example .env
docker compose up -d postgres
.venv/bin/alembic upgrade head
.venv/bin/playwright install chromium
.venv/bin/uvicorn apps.api.main:app --reload
```

`docs/xhs-mvp-smoke-test.md` must require a dedicated test account and cover: save credentials; headed QR/SMS login; verify encrypted database values; refresh an expired session; publish one test note with 1–9 images; repeat the same `job_id` and verify one platform note/DB record; simulate expired state; interrupt after submission and verify `ALERT` with no automatic retry. Include cleanup instructions that stop Compose without deleting the named volume.

- [ ] **Step 4: Run PostgreSQL integration verification**

Run: `docker compose up -d postgres`  
Expected: Postgres becomes healthy.  
Run: `POSTGRES_TEST_URL=postgresql+psycopg://omni:omni_local@localhost:5432/omni_media .venv/bin/python -m pytest tests/integration/test_postgres_migrations.py -v`  
Expected: PASS against the Compose development database.  
Run: `.venv/bin/python -m pytest -q && cd apps/web && npm test && npm run lint && npm run build`  
Expected: all commands PASS with no warnings containing secrets.

- [ ] **Step 5: Commit documentation and integration verification**

```bash
git add tests/integration/test_postgres_migrations.py docs/xhs-mvp-smoke-test.md README.md apps/web/README.md
git commit -m "docs: add xhs mvp operator workflow"
```

## Final Verification Gate

- [ ] Run `.venv/bin/python -m pytest -q` and record pass/skip counts.
- [ ] Run `docker compose config --quiet` and `docker compose ps` with PostgreSQL healthy.
- [ ] Run `.venv/bin/alembic current` and confirm it reports `20260804_0003 (head)`.
- [ ] Run `cd apps/web && npm test && npm run lint && npm run build`.
- [ ] Search runtime output with `rg -n "password|storage_state|cookie|Authorization" . -g '!docs/**' -g '!tests/**' -g '!*.py' -g '!*.ts' -g '!*.tsx'` and inspect every match for leaked secret values; no command error is acceptable.
- [ ] Perform the manual smoke test only with explicit operator credentials and a dedicated XHS test account.
