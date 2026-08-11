"""Credential API tests with a real database and redacted responses."""

from __future__ import annotations

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import delete

from apps.api import deps
from apps.api.main import app
from core.accounts.credentials import CredentialRepository
from core.accounts.login import InteractiveLoginService
from core.accounts.repository import AccountRepository
from core.models.db import get_session
from core.models.entities import AccountCredentialRow, AccountRow, InteractiveLoginRow
from core.models.schemas import AccountConfig, Platform, Vertical
from core.security.credentials import CredentialCipher


@pytest.fixture()
def credential_key() -> str:
    return Fernet.generate_key().decode()


def _account(name: str, platform: Platform) -> AccountConfig:
    return AccountConfig(
        name=name,
        platform=platform,
        vertical=Vertical.ANIMAL,
        keywords=["小红书"],
        cron="0 9 * * *",
    )


@pytest.fixture()
def client(credential_key: str):
    cipher_dependency = getattr(deps, "get_credential_cipher", None)
    if cipher_dependency is not None:
        app.dependency_overrides[cipher_dependency] = lambda: CredentialCipher(
            credential_key
        )
    with TestClient(app) as test_client:
        with get_session() as session:
            session.execute(delete(InteractiveLoginRow))
            session.execute(delete(AccountCredentialRow))
            session.execute(delete(AccountRow))
            repository = AccountRepository(session)
            repository.create(_account("xhs-facts", Platform.XHS))
            repository.create(_account("xhs-empty", Platform.XHS))
            repository.create(_account("animal-facts", Platform.MOCK))
            session.commit()
        yield test_client
    app.dependency_overrides.clear()


def test_post_and_get_credentials_are_redacted(client: TestClient) -> None:
    """Returning secrets or encrypted storage would expose account access."""
    response = client.post(
        "/accounts/xhs-facts/credentials",
        json={
            "login_identifier": "13800138000",
            "password": "never-return-me",
        },
    )

    assert response.status_code == 200
    assert response.json() == {
        "account_name": "xhs-facts",
        "platform": "xhs",
        "login_identifier_masked": "138****8000",
        "session_status": "missing",
        "session_updated_at": None,
        "last_login_error": None,
    }
    response_text = response.text
    assert "never-return-me" not in response_text
    assert "13800138000" not in response_text
    assert "password_encrypted" not in response_text
    assert "storage_state" not in response_text

    fetched = client.get("/accounts/xhs-facts/credentials")

    assert fetched.status_code == 200
    assert fetched.json() == response.json()
    assert "never-return-me" not in fetched.text
    assert "13800138000" not in fetched.text


def test_credentials_reject_unknown_or_non_xhs_account(client: TestClient) -> None:
    """Persisting credentials for unsupported accounts would violate XHS scope."""
    assert (
        client.post(
            "/accounts/nope/credentials", json={"login_identifier": "x"}
        ).status_code
        == 404
    )
    assert (
        client.post(
            "/accounts/animal-facts/credentials", json={"login_identifier": "x"}
        ).status_code
        == 409
    )


def test_get_credentials_returns_404_when_missing(client: TestClient) -> None:
    """A missing credential must not look like a successfully stored one."""
    response = client.get("/accounts/xhs-empty/credentials")

    assert response.status_code == 404
    assert response.json()["detail"] == "credentials for account xhs-empty not found"


@pytest.mark.parametrize(
    ("payload", "secret"),
    [
        (
            {
                "login_identifier": "valid-login",
                "password": ["malformed-password-secret"],
            },
            "malformed-password-secret",
        ),
        (
            {
                "login_identifier": ["malformed-login-secret"],
                "password": None,
            },
            "malformed-login-secret",
        ),
    ],
    ids=("malformed_password", "malformed_login_identifier"),
)
def test_credential_validation_errors_do_not_echo_input(
    client: TestClient, payload: dict[str, object], secret: str
) -> None:
    """Pydantic validation details must not reflect invalid credential values."""
    response = client.post("/accounts/xhs-facts/credentials", json=payload)

    assert response.status_code == 422
    assert response.json() == {"detail": "invalid credential request"}
    assert secret not in response.text


def test_credential_post_openapi_declares_request_body(client: TestClient) -> None:
    """Clients need the typed credential payload schema to call the endpoint."""
    response = client.get("/openapi.json")

    assert response.status_code == 200
    schema = response.json()
    request_body = schema["paths"]["/accounts/{name}/credentials"]["post"][
        "requestBody"
    ]
    assert request_body == {
        "required": True,
        "content": {
            "application/json": {
                "schema": {"$ref": "#/components/schemas/CredentialUpsertRequest"}
            }
        },
    }


class SuccessfulLoginDriver:
    def run(self, login_identifier: str | None, timeout_seconds: int) -> dict:
        assert timeout_seconds == 300
        return {
            "cookies": [
                {
                    "name": "session",
                    "value": "browser-only",
                    "domain": ".xiaohongshu.com",
                    "path": "/",
                }
            ],
            "origins": [],
        }


def test_login_post_returns_pollable_terminal_status(
    client: TestClient, credential_key: str
) -> None:
    """A login launch response without a usable polling resource strands the operator."""
    from apps.api.deps import get_interactive_login_service
    from core.models.db import get_session

    client.post(
        "/accounts/xhs-facts/credentials", json={"login_identifier": "13800138000"}
    )
    login_service = InteractiveLoginService(
        get_session,
        CredentialCipher(credential_key),
        lambda: SuccessfulLoginDriver(),
        run_async=False,
    )
    app.dependency_overrides[get_interactive_login_service] = lambda: login_service

    response = client.post("/accounts/xhs-facts/xhs/login")

    assert response.status_code == 202
    login_id = response.json()["login_id"]
    status = client.get(f"/accounts/xhs-facts/xhs/login/{login_id}")
    assert status.status_code == 200
    assert status.json() == {
        "login_id": login_id,
        "account_name": "xhs-facts",
        "status": "succeeded",
        "error": None,
        "created_at": status.json()["created_at"],
        "updated_at": status.json()["updated_at"],
        "finished_at": status.json()["finished_at"],
    }


def test_login_without_saved_credentials_stores_the_session(
    client: TestClient, credential_key: str
) -> None:
    """A freshly added account logs in by QR code, so its cookies must persist."""
    from apps.api.deps import get_interactive_login_service

    login_service = InteractiveLoginService(
        get_session,
        CredentialCipher(credential_key),
        lambda: SuccessfulLoginDriver(),
        run_async=False,
    )
    app.dependency_overrides[get_interactive_login_service] = lambda: login_service

    assert client.post("/accounts/xhs-empty/xhs/login").status_code == 202

    credential = client.get("/accounts/xhs-empty/credentials")
    assert credential.status_code == 200
    assert credential.json()["session_status"] == "valid"
    assert credential.json()["login_identifier_masked"] is None
    assert "browser-only" not in credential.text

    with get_session() as session:
        secrets = CredentialRepository(
            session, CredentialCipher(credential_key)
        ).get_secrets("xhs-empty")
    assert secrets is not None
    assert secrets.storage_state["cookies"][0]["value"] == "browser-only"


def test_deleting_an_account_removes_its_stored_session(
    client: TestClient, credential_key: str
) -> None:
    """Keeping cookies for a deleted account would leave usable platform access."""
    client.post(
        "/accounts/xhs-facts/credentials", json={"login_identifier": "13800138000"}
    )

    assert client.delete("/accounts/xhs-facts").status_code == 204

    with get_session() as session:
        assert session.get(AccountCredentialRow, "xhs-facts") is None
