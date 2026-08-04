"""Credential API tests with a real database and redacted responses."""

from __future__ import annotations

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from apps.api import deps
from apps.api.main import app
from core.security.credentials import CredentialCipher


@pytest.fixture()
def credential_key() -> str:
    return Fernet.generate_key().decode()


@pytest.fixture()
def accounts_config(tmp_path, monkeypatch) -> None:
    path = tmp_path / "accounts.yaml"
    path.write_text(
        """
accounts:
  - name: xhs-facts
    platform: xhs
    vertical: animal
    keywords: [小红书]
    cron: "0 9 * * *"
  - name: xhs-empty
    platform: xhs
    vertical: animal
    keywords: [小红书]
    cron: "0 9 * * *"
  - name: animal-facts
    platform: mock
    vertical: animal
    keywords: [奇特动物]
    cron: "0 9 * * *"
""".strip(),
        encoding="utf-8",
    )
    monkeypatch.setenv("OMNI_ACCOUNTS_CONFIG", str(path))


@pytest.fixture()
def client(accounts_config, credential_key: str):
    cipher_dependency = getattr(deps, "get_credential_cipher", None)
    if cipher_dependency is not None:
        app.dependency_overrides[cipher_dependency] = lambda: CredentialCipher(
            credential_key
        )
    with TestClient(app) as test_client:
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
