"""Shared dependencies for the FastAPI admin app."""

from __future__ import annotations

import os
from collections.abc import Generator

from sqlalchemy.orm import Session

from core.accounts.login import InteractiveLoginService
from core.accounts.xhs_login_page import PlaywrightXhsLoginDriver
from core.config import get_settings
from core.models.db import get_session
from core.security.credentials import CredentialCipher

# Default path of the accounts YAML config; can be overridden via env so
# tests and deployments can point elsewhere without touching the CWD.
ACCOUNTS_CONFIG_ENV = "OMNI_ACCOUNTS_CONFIG"
DEFAULT_ACCOUNTS_CONFIG_PATH = "configs/accounts.yaml"


def get_accounts_config_path() -> str:
    """Path of the accounts YAML config (env-overridable)."""
    return os.environ.get(ACCOUNTS_CONFIG_ENV, DEFAULT_ACCOUNTS_CONFIG_PATH)


def get_credential_cipher() -> CredentialCipher:
    """Build the credential cipher from application settings."""
    return CredentialCipher(get_settings().credential_key)


def get_interactive_login_service() -> InteractiveLoginService:
    """Build a login service whose operations create their own DB sessions."""
    return InteractiveLoginService(
        session_factory=get_session,
        cipher=get_credential_cipher(),
        driver_factory=PlaywrightXhsLoginDriver,
    )


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency yielding a DB session, closed after the request.

    Works whether ``core.models.db.get_session`` is a context manager or a
    session factory (SQLAlchemy ``Session`` is itself a context manager).
    """
    with get_session() as session:
        yield session
