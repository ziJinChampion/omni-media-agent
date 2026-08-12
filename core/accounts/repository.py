"""Persistence boundary for account configuration.

Accounts are operator-managed records rather than deployment config, so the
full ``AccountConfig`` DTO is stored as JSON in ``accounts.config_json`` while
``name``/``platform``/``vertical`` stay as columns for querying.
"""

from __future__ import annotations

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from core.models.entities import AccountCredentialRow, AccountRow, InteractiveLoginRow
from core.models.schemas import AccountConfig, PostLanguage


class AccountAlreadyExistsError(ValueError):
    """Raised when creating an account whose name is already taken."""


class AccountRepository:
    """Read and write account configuration rows."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def list_all(self) -> list[AccountConfig]:
        """Return every account in creation order."""
        rows = self._session.scalars(
            select(AccountRow).order_by(AccountRow.created_at, AccountRow.id)
        ).all()
        return [self._to_config(row) for row in rows]

    def get(self, name: str) -> AccountConfig | None:
        """Return one account config, or ``None`` when the name is unknown."""
        row = self._row(name)
        return self._to_config(row) if row is not None else None

    def create(self, config: AccountConfig) -> AccountConfig:
        """Persist a new account, rejecting a duplicate name."""
        row = AccountRow(
            name=config.name,
            platform=config.platform.value,
            vertical=config.vertical.value,
            config_json=config.model_dump_json(),
        )
        try:
            with self._session.begin_nested():
                self._session.add(row)
                self._session.flush()
        except IntegrityError as exc:
            raise AccountAlreadyExistsError(config.name) from exc
        return self._to_config(row)

    def set_language(self, name: str, language: PostLanguage) -> AccountConfig | None:
        """Change an existing account's post language, or ``None`` if unknown.

        Recreating the account instead would drop its saved platform session.
        """
        row = self._row(name)
        if row is None:
            return None
        config = self._to_config(row).model_copy(update={"language": language})
        row.config_json = config.model_dump_json()
        self._session.flush()
        return config

    def delete(self, name: str) -> bool:
        """Delete an account plus the session secrets tied to it.

        Leaving credentials behind would keep decryptable platform cookies for
        an account the operator believes is gone, so they are removed here.
        """
        row = self._row(name)
        if row is None:
            return False
        self._session.delete(row)
        self._session.execute(
            delete(AccountCredentialRow).where(
                AccountCredentialRow.account_name == name
            )
        )
        self._session.execute(
            delete(InteractiveLoginRow).where(InteractiveLoginRow.account_name == name)
        )
        self._session.flush()
        return True

    def _row(self, name: str) -> AccountRow | None:
        return self._session.scalar(select(AccountRow).where(AccountRow.name == name))

    @staticmethod
    def _to_config(row: AccountRow) -> AccountConfig:
        return AccountConfig.model_validate_json(row.config_json)
