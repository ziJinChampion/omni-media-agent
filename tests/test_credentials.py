from cryptography.fernet import Fernet, InvalidToken
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from core.accounts.credentials import CredentialRepository
from core.models.entities import AccountCredentialRow, Base
from core.models.schemas import Platform, SessionStatus
from core.security.credentials import CredentialCipher, CredentialConfigurationError


@pytest.fixture
def session():
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    with Session(engine) as database_session:
        yield database_session


def test_cipher_round_trip_uses_versioned_ciphertext():
    """Removing the version prefix or encryption would expose secret values."""
    cipher = CredentialCipher(Fernet.generate_key().decode())

    token = cipher.encrypt("secret-value")

    assert token.startswith("v1:")
    assert cipher.decrypt(token) == "secret-value"
    assert "secret-value" not in token


def test_wrong_key_rejects_ciphertext():
    """Using a different credential key must not reveal the stored secret."""
    token = CredentialCipher(Fernet.generate_key().decode()).encrypt("secret")

    with pytest.raises(InvalidToken):
        CredentialCipher(Fernet.generate_key().decode()).decrypt(token)


def test_empty_credential_key_is_rejected():
    """Accepting a blank key would permit an unusable encryption setup."""
    with pytest.raises(CredentialConfigurationError):
        CredentialCipher("")


def test_cipher_rejects_unversioned_ciphertext():
    """Accepting legacy-looking tokens would bypass the storage-format contract."""
    cipher = CredentialCipher(Fernet.generate_key().decode())

    with pytest.raises(InvalidToken):
        cipher.decrypt("not-a-versioned-token")


def test_mask_identifier_redacts_phone_email_and_other_identifiers():
    """Masking regressions could expose account identifiers in public responses."""
    from core.security.credentials import mask_identifier

    assert mask_identifier("13800138000") == "138****8000"
    assert mask_identifier("alice@example.com") == "al***@example.com"
    assert mask_identifier("alice") == "a***e"


def test_repository_never_returns_plaintext_in_public_dto(session):
    """Public credential views must not gain password or raw-login fields."""
    repo = CredentialRepository(session, CredentialCipher(Fernet.generate_key().decode()))

    repo.upsert("xhs-animal", Platform.XHS, "13800138000", "pw", None)
    public = repo.get_public("xhs-animal")

    assert public is not None
    assert public.login_identifier_masked == "138****8000"
    assert public.session_status is SessionStatus.MISSING
    assert not hasattr(public, "password")
    assert not hasattr(public, "login_identifier")


def test_repository_encrypts_secrets_and_preserves_omitted_values(session):
    """Omitting optional secrets during an update must not erase valid credentials."""
    cipher = CredentialCipher(Fernet.generate_key().decode())
    repo = CredentialRepository(session, cipher)
    state = {"cookies": [{"name": "session", "value": "secret-cookie"}]}
    repo.upsert("xhs-animal", Platform.XHS, "alice@example.com", "pw", state)

    row = session.get(AccountCredentialRow, "xhs-animal")
    assert row is not None
    assert "alice@example.com" not in row.login_identifier_encrypted
    assert row.password_encrypted != "pw"
    assert "secret-cookie" not in row.storage_state_encrypted

    repo.upsert("xhs-animal", Platform.XHS, "bob@example.com")
    secrets = repo.get_secrets("xhs-animal")

    assert secrets is not None
    assert secrets.login_identifier == "bob@example.com"
    assert secrets.password == "pw"
    assert secrets.storage_state == state


def test_update_session_enables_a_valid_encrypted_session(session):
    """A successful interactive login must replace only the stored session state."""
    cipher = CredentialCipher(Fernet.generate_key().decode())
    repo = CredentialRepository(session, cipher)
    repo.upsert("xhs-animal", Platform.XHS, "13800138000")
    state = {"cookies": [{"name": "session", "value": "new-cookie"}]}

    public = repo.update_session("xhs-animal", state)

    assert public.session_status is SessionStatus.VALID
    assert public.session_updated_at is not None
    assert repo.get_secrets("xhs-animal").storage_state == state
