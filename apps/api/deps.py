"""Shared dependencies for the FastAPI admin app."""

from __future__ import annotations

from collections.abc import Generator

from sqlalchemy.orm import Session

from core.accounts.login import InteractiveLoginService
from core.accounts.xhs_login_page import PlaywrightXhsLoginDriver
from core.config import get_settings
from core.models.db import get_session
from core.security.credentials import CredentialCipher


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
