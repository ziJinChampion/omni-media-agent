"""Account repository tests covering storage, uniqueness, and cleanup."""

from __future__ import annotations

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from core.accounts.credentials import CredentialRepository
from core.accounts.repository import AccountAlreadyExistsError, AccountRepository
from core.models.entities import AccountCredentialRow, Base, InteractiveLoginRow
from core.models.schemas import AccountConfig, LoginStatus, Platform, Vertical
from core.security.credentials import CredentialCipher


@pytest.fixture()
def session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as database_session:
        yield database_session


def _account(name: str, platform: Platform = Platform.XHS) -> AccountConfig:
    return AccountConfig(
        name=name,
        platform=platform,
        vertical=Vertical.ANIMAL,
        keywords=["深海生物"],
        cron="0 9 * * *",
        style_prompt="短句",
        human_review=True,
        max_posts_per_day=3,
    )


def test_created_account_round_trips_every_field(session) -> None:
    """Dropping a field on read would silently change scheduling behaviour."""
    repository = AccountRepository(session)
    config = _account("xhs-animal")

    repository.create(config)

    assert repository.get("xhs-animal") == config
    assert repository.list_all() == [config]


def test_create_rejects_a_duplicate_name(session) -> None:
    """Duplicate names make credentials and jobs ambiguous between accounts."""
    repository = AccountRepository(session)
    repository.create(_account("xhs-animal"))

    with pytest.raises(AccountAlreadyExistsError):
        repository.create(_account("xhs-animal", Platform.MOCK))

    assert len(repository.list_all()) == 1


def test_delete_removes_credentials_and_login_history(session) -> None:
    """Orphan credentials would keep decryptable platform cookies after deletion."""
    repository = AccountRepository(session)
    repository.create(_account("xhs-animal"))
    CredentialRepository(
        session, CredentialCipher(Fernet.generate_key().decode())
    ).update_session("xhs-animal", {"cookies": [{"name": "web_session"}]})
    session.add(
        InteractiveLoginRow(
            account_name="xhs-animal", status=LoginStatus.SUCCEEDED.value
        )
    )
    session.flush()

    assert repository.delete("xhs-animal") is True

    assert repository.get("xhs-animal") is None
    assert session.get(AccountCredentialRow, "xhs-animal") is None
    assert session.query(InteractiveLoginRow).count() == 0


def test_delete_reports_an_unknown_account(session) -> None:
    """Silently succeeding would let the API return 204 for a name it never had."""
    assert AccountRepository(session).delete("missing") is False
