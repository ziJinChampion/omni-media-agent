"""Account repository tests covering storage, uniqueness, and cleanup."""

from __future__ import annotations

import json

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from core.accounts.credentials import CredentialRepository
from core.accounts.repository import AccountAlreadyExistsError, AccountRepository
from core.models.entities import (
    AccountCredentialRow,
    AccountRow,
    Base,
    InteractiveLoginRow,
)
from core.models.schemas import (
    AccountConfig,
    LoginStatus,
    Platform,
    PostLanguage,
    Vertical,
)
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
        language=PostLanguage.JA,
    )


def test_created_account_round_trips_every_field(session) -> None:
    """Dropping a field on read would silently change scheduling behaviour."""
    repository = AccountRepository(session)
    config = _account("xhs-animal")

    repository.create(config)

    assert repository.get("xhs-animal") == config
    assert repository.list_all() == [config]


def test_account_saved_before_the_language_option_reads_back_as_chinese(session) -> None:
    """Rows written before the option have no language key; loading must not fail."""
    repository = AccountRepository(session)
    stored = json.loads(_account("legacy").model_dump_json())
    del stored["language"]
    session.add(
        AccountRow(
            name="legacy",
            platform=stored["platform"],
            vertical=stored["vertical"],
            config_json=json.dumps(stored),
        )
    )
    session.flush()

    loaded = repository.get("legacy")

    assert loaded is not None
    assert loaded.language is PostLanguage.ZH


def test_set_language_keeps_every_other_field(session) -> None:
    """Changing the language must not disturb schedule, keywords or style."""
    repository = AccountRepository(session)
    config = repository.create(_account("xhs-animal"))

    updated = repository.set_language("xhs-animal", PostLanguage.KO)

    assert updated == config.model_copy(update={"language": PostLanguage.KO})
    assert repository.get("xhs-animal") == updated


def test_set_language_on_an_unknown_account_returns_none(session) -> None:
    assert AccountRepository(session).set_language("nope", PostLanguage.EN) is None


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
