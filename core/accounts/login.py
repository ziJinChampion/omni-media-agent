"""State machine for human-assisted XHS browser re-login."""

from __future__ import annotations

import threading
from collections.abc import Callable
from datetime import datetime, timedelta, timezone

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from core.accounts.credentials import CredentialRepository
from core.accounts.xhs_login_page import XhsLoginDriver
from core.models.entities import InteractiveLoginRow
from core.models.schemas import InteractiveLoginPublic, LoginStatus, Platform
from core.security.credentials import CredentialCipher


_ACTIVE_STATUSES = (LoginStatus.PENDING.value, LoginStatus.WAITING_FOR_USER.value)
_LOGIN_TIMEOUT_SECONDS = 300
_LOGIN_TIMEOUT_ERROR = "interactive login timed out"


class LoginAlreadyRunningError(RuntimeError):
    """Raised when an account already has an in-progress browser login."""


class LoginNotFoundError(KeyError):
    """Raised when a poll refers to no login for the requested account."""


class InteractiveLoginService:
    """Create, execute, and poll independent interactive-login operations."""

    def __init__(
        self,
        session_factory: Callable[[], Session],
        cipher: CredentialCipher,
        driver_factory: Callable[[], XhsLoginDriver],
        run_async: bool = True,
    ) -> None:
        self._session_factory = session_factory
        self._cipher = cipher
        self._driver_factory = driver_factory
        self._run_async = run_async

    def start(self, account_name: str) -> str:
        """Persist a pending login and execute it without sharing DB sessions."""
        session = self._session_factory()
        try:
            now = datetime.now(timezone.utc)
            stale = session.scalar(
                select(InteractiveLoginRow.id).where(
                    InteractiveLoginRow.account_name == account_name,
                    InteractiveLoginRow.status.in_(_ACTIVE_STATUSES),
                    InteractiveLoginRow.updated_at
                    < now - timedelta(seconds=_LOGIN_TIMEOUT_SECONDS),
                )
            )
            if stale is not None:
                self._expire_stale_active_logins(session, account_name, now)
            active = session.scalar(
                select(InteractiveLoginRow.id).where(
                    InteractiveLoginRow.account_name == account_name,
                    InteractiveLoginRow.status.in_(_ACTIVE_STATUSES),
                )
            )
            if active is not None:
                raise LoginAlreadyRunningError(
                    f"an interactive login is already running for {account_name}"
                )
            row = InteractiveLoginRow(
                account_name=account_name, status=LoginStatus.PENDING.value
            )
            session.add(row)
            session.commit()
            login_id = row.id
        except IntegrityError as exc:
            session.rollback()
            raise LoginAlreadyRunningError(
                f"an interactive login is already running for {account_name}"
            ) from exc
        finally:
            session.close()

        if self._run_async:
            threading.Thread(
                target=self._execute, args=(login_id,), daemon=True
            ).start()
        else:
            self._execute(login_id)
        return login_id

    def get(self, account_name: str, login_id: str) -> InteractiveLoginPublic:
        """Return an operator-safe snapshot for the requested login operation."""
        session = self._session_factory()
        try:
            row = session.get(InteractiveLoginRow, login_id)
            if row is None or row.account_name != account_name:
                raise LoginNotFoundError(login_id)
            return self._to_public(row)
        finally:
            session.close()

    def _execute(self, login_id: str) -> None:
        """Run a browser login, always using sessions owned by this operation."""
        session = self._session_factory()
        try:
            row = session.scalar(
                select(InteractiveLoginRow)
                .where(
                    InteractiveLoginRow.id == login_id,
                    InteractiveLoginRow.status == LoginStatus.PENDING.value,
                    InteractiveLoginRow.updated_at
                    >= datetime.now(timezone.utc)
                    - timedelta(seconds=_LOGIN_TIMEOUT_SECONDS),
                )
                .with_for_update()
            )
            if row is None:
                return
            row.status = LoginStatus.WAITING_FOR_USER.value
            row.error = None
            session.commit()
            secrets = CredentialRepository(session, self._cipher).get_secrets(
                row.account_name
            )
            account_name = row.account_name
            login_identifier = secrets.login_identifier if secrets is not None else None
        except Exception:
            session.rollback()
            self._finish(login_id, LoginStatus.FAILED, "interactive login failed")
            return
        finally:
            session.close()

        try:
            state = self._driver_factory().run(login_identifier, _LOGIN_TIMEOUT_SECONDS)
        except TimeoutError:
            self._finish(login_id, LoginStatus.TIMED_OUT, _LOGIN_TIMEOUT_ERROR)
            return
        except Exception:
            self._finish(login_id, LoginStatus.FAILED, "interactive login failed")
            return

        session = self._session_factory()
        try:
            row = session.scalar(
                select(InteractiveLoginRow)
                .where(
                    InteractiveLoginRow.id == login_id,
                    InteractiveLoginRow.status.in_(_ACTIVE_STATUSES),
                    InteractiveLoginRow.updated_at
                    >= datetime.now(timezone.utc)
                    - timedelta(seconds=_LOGIN_TIMEOUT_SECONDS),
                )
                .with_for_update()
            )
            if row is None:
                return
            CredentialRepository(session, self._cipher).update_session(
                row.account_name, state, Platform.XHS
            )
            row.status = LoginStatus.SUCCEEDED.value
            row.error = None
            row.finished_at = datetime.now(timezone.utc)
            session.commit()
        except Exception:
            session.rollback()
            self._finish(login_id, LoginStatus.FAILED, "interactive login failed")
        finally:
            session.close()

    def _finish(self, login_id: str, status: LoginStatus, error: str) -> None:
        """Persist a sanitized terminal result in a service-owned session."""
        session = self._session_factory()
        try:
            row = session.scalar(
                select(InteractiveLoginRow)
                .where(
                    InteractiveLoginRow.id == login_id,
                    InteractiveLoginRow.status.in_(_ACTIVE_STATUSES),
                )
                .with_for_update()
            )
            if row is None:
                return
            row.status = status.value
            row.error = error
            row.finished_at = datetime.now(timezone.utc)
            session.commit()
        finally:
            session.close()

    @staticmethod
    def _expire_stale_active_logins(
        session: Session, account_name: str, now: datetime
    ) -> None:
        """Atomically release a crash-abandoned browser-login slot."""
        session.execute(
            update(InteractiveLoginRow)
            .where(
                InteractiveLoginRow.account_name == account_name,
                InteractiveLoginRow.status.in_(_ACTIVE_STATUSES),
                InteractiveLoginRow.updated_at
                < now - timedelta(seconds=_LOGIN_TIMEOUT_SECONDS),
            )
            .values(
                status=LoginStatus.TIMED_OUT.value,
                error=_LOGIN_TIMEOUT_ERROR,
                finished_at=now,
                updated_at=now,
            )
        )

    @staticmethod
    def _to_public(row: InteractiveLoginRow) -> InteractiveLoginPublic:
        return InteractiveLoginPublic(
            login_id=row.id,
            account_name=row.account_name,
            status=LoginStatus(row.status),
            error=row.error,
            created_at=row.created_at,
            updated_at=row.updated_at,
            finished_at=row.finished_at,
        )
