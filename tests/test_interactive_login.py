"""Interactive XHS login service tests using deterministic fake drivers."""

from __future__ import annotations

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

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
