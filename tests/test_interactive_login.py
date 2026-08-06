"""Interactive XHS login service tests using deterministic fake drivers."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import create_engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from core.accounts import xhs_login_page
from core.accounts.credentials import CredentialRepository
from core.accounts.login import (
    InteractiveLoginService,
    LoginAlreadyRunningError,
)
from core.models.entities import Base, InteractiveLoginRow
from core.models.schemas import LoginStatus, Platform
from core.security.credentials import CredentialCipher


class SuccessfulLoginDriver:
    """External browser boundary replaced with a complete authenticated state."""

    def run(self, login_identifier: str | None, timeout_seconds: int) -> dict:
        assert login_identifier == "13800138000"
        assert timeout_seconds == 300
        return {
            "cookies": [
                {
                    "name": "a",
                    "value": "b",
                    "domain": ".xiaohongshu.com",
                    "path": "/",
                }
            ],
            "origins": [],
        }


class TimeoutLoginDriver:
    def run(self, login_identifier: str | None, timeout_seconds: int) -> dict:
        raise TimeoutError("verification window expired")


class FailingLoginDriver:
    def run(self, login_identifier: str | None, timeout_seconds: int) -> dict:
        raise RuntimeError("cookie=secret-cookie https://creator.xiaohongshu.com/private")


class FakeLoginPage:
    def __init__(self, url_after_navigation: str, has_creator_marker: bool) -> None:
        self._url_after_navigation = url_after_navigation
        self._has_creator_marker = has_creator_marker
        self.url = "https://creator.xiaohongshu.com/"

    def goto(self, url: str, wait_until: str) -> None:
        assert url == "https://creator.xiaohongshu.com/"
        assert wait_until == "domcontentloaded"
        self.url = self._url_after_navigation

    def wait_for_url(self, predicate, timeout: int) -> None:
        assert timeout == 300_000
        if not predicate(self.url):
            raise xhs_login_page.PlaywrightTimeoutError("not authenticated")

    def wait_for_selector(self, selector: str, *, state: str, timeout: int) -> None:
        assert selector == 'a[href*="/publish/"]'
        assert state == "visible"
        assert timeout == 300_000
        if not self._has_creator_marker:
            raise xhs_login_page.PlaywrightTimeoutError("not authenticated")


class FakeLoginContext:
    def __init__(
        self,
        url_after_navigation: str,
        has_creator_marker: bool,
        cookies: list[dict[str, str]],
    ) -> None:
        self._url_after_navigation = url_after_navigation
        self._has_creator_marker = has_creator_marker
        self._cookies = cookies
        self.closed = False

    def new_page(self) -> FakeLoginPage:
        return FakeLoginPage(self._url_after_navigation, self._has_creator_marker)

    def cookies(self) -> list[dict[str, str]]:
        return self._cookies

    def storage_state(self) -> dict:
        return {"cookies": [{"name": "web_session"}], "origins": []}

    def close(self) -> None:
        self.closed = True


class FakeLoginBrowser:
    def __init__(
        self,
        url_after_navigation: str,
        has_creator_marker: bool,
        cookies: list[dict[str, str]],
    ) -> None:
        self.context = FakeLoginContext(
            url_after_navigation, has_creator_marker, cookies
        )
        self.closed = False

    def new_context(self) -> FakeLoginContext:
        return self.context

    def close(self) -> None:
        self.closed = True


class FakeLoginPlaywright:
    def __init__(
        self,
        url_after_navigation: str,
        has_creator_marker: bool,
        cookies: list[dict[str, str]],
    ) -> None:
        self.browser = FakeLoginBrowser(
            url_after_navigation, has_creator_marker, cookies
        )
        self.chromium = self

    def launch(self, *, headless: bool) -> FakeLoginBrowser:
        assert headless is False
        return self.browser


class FakePlaywrightContextManager:
    def __init__(
        self,
        url_after_navigation: str,
        has_creator_marker: bool,
        cookies: list[dict[str, str]],
    ) -> None:
        self.playwright = FakeLoginPlaywright(
            url_after_navigation, has_creator_marker, cookies
        )

    def __enter__(self) -> FakeLoginPlaywright:
        return self.playwright

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        return None


@pytest.fixture()
def cipher() -> CredentialCipher:
    return CredentialCipher(Fernet.generate_key().decode())


@pytest.fixture()
def session_factory(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'interactive-login.db'}")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, expire_on_commit=False)


@pytest.fixture()
def credential_account(session_factory, cipher: CredentialCipher) -> None:
    session = session_factory()
    repository = CredentialRepository(session, cipher)
    repository.upsert("xhs-facts", Platform.XHS, "13800138000")
    session.commit()
    session.close()


def _get_secrets(session_factory, cipher: CredentialCipher):
    session = session_factory()
    try:
        return CredentialRepository(session, cipher).get_secrets("xhs-facts")
    finally:
        session.close()


def _install_fake_playwright(
    monkeypatch,
    *,
    url: str,
    has_creator_marker: bool,
    cookies: list[dict[str, str]],
) -> None:
    monkeypatch.setattr(
        xhs_login_page,
        "sync_playwright",
        lambda: FakePlaywrightContextManager(url, has_creator_marker, cookies),
    )


def test_initial_creator_url_cannot_complete_login(monkeypatch) -> None:
    """Saving storage from the initial URL would replace a valid session unauthenticated."""
    _install_fake_playwright(
        monkeypatch,
        url="https://creator.xiaohongshu.com/",
        has_creator_marker=False,
        cookies=[],
    )

    with pytest.raises(TimeoutError):
        xhs_login_page.PlaywrightXhsLoginDriver().run(None, 300)


@pytest.mark.parametrize(
    ("url", "has_creator_marker", "cookies"),
    [
        (
            "https://creator.xiaohongshu.com/home",
            True,
            [],
        ),
        (
            "https://creator.xiaohongshu.com/publish/publish",
            False,
            [
                {
                    "name": "web_session",
                    "value": "stale-token",
                    "domain": ".xiaohongshu.com",
                }
            ],
        ),
        (
            "https://creator.xiaohongshu.com/signin",
            True,
            [
                {
                    "name": "web_session",
                    "value": "bogus-token",
                    "domain": ".xiaohongshu.com",
                }
            ],
        ),
        (
            "https://creator.xiaohongshu.com/publish/publish",
            True,
            [
                {
                    "name": "web_session",
                    "value": "attacker-token",
                    "domain": ".evilxiaohongshu.com",
                }
            ],
        ),
    ],
    ids=(
        "publish_link_without_cookie",
        "cookie_without_creator_ui",
        "signin_with_link_and_cookie",
        "lookalike_cookie_domain",
    ),
)
def test_incomplete_authentication_evidence_cannot_complete_login(
    monkeypatch, url, has_creator_marker, cookies
) -> None:
    """Any missing authentication signal must preserve the existing session."""
    _install_fake_playwright(
        monkeypatch,
        url=url,
        has_creator_marker=has_creator_marker,
        cookies=cookies,
    )

    with pytest.raises(TimeoutError):
        xhs_login_page.PlaywrightXhsLoginDriver().run(None, 300)


def test_all_authentication_signals_can_complete_login(monkeypatch) -> None:
    """A complete authenticated creator state must remain usable after re-login."""
    _install_fake_playwright(
        monkeypatch,
        url="https://creator.xiaohongshu.com/publish/publish",
        has_creator_marker=True,
        cookies=[
            {
                "name": "web_session",
                "value": "authenticated-token",
                "domain": ".xiaohongshu.com",
            }
        ],
    )

    state = xhs_login_page.PlaywrightXhsLoginDriver().run(None, 300)

    assert state == {"cookies": [{"name": "web_session"}], "origins": []}


def test_successful_login_encrypts_new_state(session_factory, cipher, credential_account):
    """Skipping session replacement after browser success would leave login unusable."""
    service = InteractiveLoginService(
        session_factory, cipher, lambda: SuccessfulLoginDriver(), run_async=False
    )

    login_id = service.start("xhs-facts")

    assert service.get("xhs-facts", login_id).status is LoginStatus.SUCCEEDED
    assert _get_secrets(session_factory, cipher).storage_state["cookies"][0]["name"] == "a"


def test_timed_out_login_preserves_previous_state(
    session_factory, cipher, credential_account
):
    """Writing partial state after a timeout would discard an otherwise valid session."""
    session = session_factory()
    CredentialRepository(session, cipher).update_session(
        "xhs-facts", {"cookies": [{"name": "old"}], "origins": []}
    )
    session.commit()
    session.close()
    service = InteractiveLoginService(
        session_factory, cipher, lambda: TimeoutLoginDriver(), run_async=False
    )

    login_id = service.start("xhs-facts")

    assert service.get("xhs-facts", login_id).status is LoginStatus.TIMED_OUT
    assert _get_secrets(session_factory, cipher).storage_state["cookies"][0]["name"] == "old"


def test_start_rejects_an_existing_active_login(
    session_factory, cipher, credential_account
):
    """Allowing two concurrent browser sessions can overwrite a fresh login state."""
    session = session_factory()
    session.add(
        InteractiveLoginRow(
            account_name="xhs-facts", status=LoginStatus.WAITING_FOR_USER.value
        )
    )
    session.commit()
    session.close()
    service = InteractiveLoginService(
        session_factory, cipher, lambda: SuccessfulLoginDriver(), run_async=False
    )

    with pytest.raises(LoginAlreadyRunningError):
        service.start("xhs-facts")


@pytest.mark.parametrize(
    "status",
    (LoginStatus.PENDING, LoginStatus.WAITING_FOR_USER),
)
def test_restart_reclaims_a_stale_active_login_before_starting_a_new_one(
    session_factory, cipher, credential_account, status
):
    """A crash-abandoned login older than its 300-second window cannot block re-login."""
    stale_at = datetime.now(timezone.utc) - timedelta(seconds=301)
    session = session_factory()
    stale = InteractiveLoginRow(
        account_name="xhs-facts",
        status=status.value,
        created_at=stale_at,
        updated_at=stale_at,
    )
    session.add(stale)
    session.commit()
    stale_id = stale.id
    session.close()

    restarted_service = InteractiveLoginService(
        session_factory, cipher, lambda: SuccessfulLoginDriver(), run_async=False
    )

    new_login_id = restarted_service.start("xhs-facts")

    session = session_factory()
    try:
        abandoned = session.get(InteractiveLoginRow, stale_id)
        replacement = session.get(InteractiveLoginRow, new_login_id)
        assert abandoned is not None
        assert abandoned.status == LoginStatus.TIMED_OUT.value
        assert abandoned.error == "interactive login timed out"
        assert abandoned.finished_at is not None
        assert replacement is not None
        assert replacement.status == LoginStatus.SUCCEEDED.value
    finally:
        session.close()


def test_active_login_constraint_rejects_competing_sessions(session_factory) -> None:
    """A second active row must fail even when it bypasses the service pre-check."""
    first = session_factory()
    first.add(
        InteractiveLoginRow(account_name="xhs-facts", status=LoginStatus.PENDING.value)
    )
    first.commit()
    first.close()

    second = session_factory()
    second.add(
        InteractiveLoginRow(account_name="xhs-facts", status=LoginStatus.PENDING.value)
    )
    with pytest.raises(IntegrityError):
        second.commit()
    second.close()


def test_start_maps_a_racing_active_insert_to_login_conflict(session_factory, cipher):
    """An IntegrityError from a concurrent start must become the API's 409 domain error."""
    base_session_factory = session_factory
    injected = False

    class RacingSession(base_session_factory.class_):
        def scalar(self, statement, *args, **kwargs):
            nonlocal injected
            result = super().scalar(statement, *args, **kwargs)
            if not injected:
                injected = True
                rival = base_session_factory()
                try:
                    rival.add(
                        InteractiveLoginRow(
                            account_name="xhs-facts", status=LoginStatus.PENDING.value
                        )
                    )
                    rival.commit()
                finally:
                    rival.close()
            return result

    racing_factory = sessionmaker(
        bind=base_session_factory.kw["bind"],
        class_=RacingSession,
        expire_on_commit=False,
    )
    service = InteractiveLoginService(
        racing_factory, cipher, lambda: SuccessfulLoginDriver(), run_async=False
    )

    with pytest.raises(LoginAlreadyRunningError):
        service.start("xhs-facts")


def test_failed_login_sanitizes_the_browser_error(
    session_factory, cipher, credential_account
):
    """Persisting browser exception text could expose cookies or authenticated URLs."""
    service = InteractiveLoginService(
        session_factory, cipher, lambda: FailingLoginDriver(), run_async=False
    )

    login_id = service.start("xhs-facts")
    result = service.get("xhs-facts", login_id)

    assert result.status is LoginStatus.FAILED
    assert result.error == "interactive login failed"
    assert "secret-cookie" not in result.error
    assert "creator.xiaohongshu.com" not in result.error
