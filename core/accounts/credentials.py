"""Persistence boundary for encrypted account credentials."""

from __future__ import annotations

import json
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from core.models.entities import AccountCredentialRow
from core.models.schemas import (
    CredentialPublic,
    CredentialSecrets,
    Platform,
    SessionStatus,
)
from core.security.credentials import CredentialCipher, mask_identifier


class CredentialRepository:
    """Store ciphertext while exposing separate public and secret DTOs."""

    def __init__(self, session: Session, cipher: CredentialCipher) -> None:
        self._session = session
        self._cipher = cipher

    def upsert(
        self,
        account_name: str,
        platform: Platform,
        login_identifier: str | None = None,
        password: str | None = None,
        storage_state: dict | None = None,
    ) -> CredentialPublic:
        """Create or update credentials without clearing omitted optional secrets."""
        row = self._ensure_row(account_name, platform)
        row.platform = platform.value
        if login_identifier is not None:
            row.login_identifier_encrypted = self._cipher.encrypt(login_identifier)

        if password is not None:
            row.password_encrypted = self._cipher.encrypt(password)
        if storage_state is not None:
            row.storage_state_encrypted = self._cipher.encrypt(json.dumps(storage_state))

        self._session.flush()
        return self._to_public(row)

    def get_public(self, account_name: str) -> CredentialPublic | None:
        """Return redacted credential metadata for an account, if present."""
        row = self._session.get(AccountCredentialRow, account_name)
        return self._to_public(row) if row is not None else None

    def update_session(
        self,
        account_name: str,
        storage_state: dict,
        platform: Platform = Platform.XHS,
    ) -> CredentialPublic:
        """Store a freshly authenticated browser session for an account.

        A first-time QR-code login has no credential row yet, so one is created
        to hold the resulting cookies.
        """
        row = self._ensure_row(account_name, platform)
        row.storage_state_encrypted = self._cipher.encrypt(json.dumps(storage_state))
        row.session_status = SessionStatus.VALID.value
        row.session_updated_at = datetime.now(timezone.utc)
        row.last_login_error = None
        self._session.flush()
        return self._to_public(row)

    def get_secrets(self, account_name: str) -> CredentialSecrets | None:
        """Decrypt credentials for trusted internal callers only."""
        row = self._session.get(AccountCredentialRow, account_name)
        if row is None:
            return None
        return CredentialSecrets(
            account_name=row.account_name,
            platform=Platform(row.platform),
            login_identifier=self._decrypt_identifier(row),
            password=(
                self._cipher.decrypt(row.password_encrypted)
                if row.password_encrypted is not None
                else None
            ),
            storage_state=(
                json.loads(self._cipher.decrypt(row.storage_state_encrypted))
                if row.storage_state_encrypted is not None
                else None
            ),
        )

    def _ensure_row(
        self, account_name: str, platform: Platform
    ) -> AccountCredentialRow:
        row = self._session.get(AccountCredentialRow, account_name)
        if row is None:
            row = AccountCredentialRow(
                account_name=account_name,
                platform=platform.value,
                session_status=SessionStatus.MISSING.value,
            )
            self._session.add(row)
        return row

    def _decrypt_identifier(self, row: AccountCredentialRow) -> str | None:
        if row.login_identifier_encrypted is None:
            return None
        return self._cipher.decrypt(row.login_identifier_encrypted)

    def _to_public(self, row: AccountCredentialRow) -> CredentialPublic:
        identifier = self._decrypt_identifier(row)
        return CredentialPublic(
            account_name=row.account_name,
            platform=Platform(row.platform),
            login_identifier_masked=(
                mask_identifier(identifier) if identifier is not None else None
            ),
            session_status=SessionStatus(row.session_status),
            session_updated_at=row.session_updated_at,
            last_login_error=row.last_login_error,
        )
