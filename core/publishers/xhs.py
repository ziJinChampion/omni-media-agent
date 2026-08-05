"""Account-scoped XHS publishing adapter with durable job idempotency."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Callable

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from core.accounts.credentials import CredentialRepository
from core.config import Settings
from core.models.db import get_session
from core.models.entities import AccountCredentialRow, PublishRecordRow
from core.models.schemas import (
    DraftContent,
    Metrics,
    Platform,
    PublishResult,
    SessionStatus,
)
from core.publishers.xhs_assets import download_images
from core.publishers.xhs_errors import (
    XhsPublishError,
    XhsPublishUnknownError,
    XhsSessionExpiredError,
)
from core.publishers.xhs_page import PlaywrightXhsPageDriver, XhsPageDriver
from core.security.credentials import CredentialCipher


class XhsAdapter:
    """Publish for one XHS account, using the database as the idempotency ledger."""

    platform: Platform = Platform.XHS

    def __init__(
        self,
        account_name: str,
        session_factory: Callable[[], Session] = get_session,
        page_driver: XhsPageDriver | None = None,
    ) -> None:
        if not account_name:
            raise ValueError("XHS adapter requires an account name")
        self._account_name = account_name
        self._session_factory = session_factory
        self._page_driver = page_driver or PlaywrightXhsPageDriver()

    def check_session(self) -> bool:
        """Return whether this account has a currently valid stored session."""
        try:
            with self._session_factory() as session:
                public = CredentialRepository(session, self._cipher()).get_public(
                    self._account_name
                )
                return (
                    public is not None
                    and public.platform is Platform.XHS
                    and public.session_status is SessionStatus.VALID
                )
        except Exception:
            return False

    def publish(self, draft: DraftContent, job_id: str) -> PublishResult:
        """Publish once per job, returning the persisted result on every replay."""
        try:
            existing = self._existing_record(job_id)
        except SQLAlchemyError:
            raise XhsPublishError() from None
        if existing is not None:
            return self._result_from_record(existing)

        try:
            storage_state = self._storage_state()
            with TemporaryDirectory(prefix="omni-xhs-") as directory:
                image_paths = download_images(draft.image_urls, target=Path(directory))
                platform_post_id = self._page_driver.publish(
                    storage_state, draft, image_paths
                )
        except XhsSessionExpiredError:
            self._mark_session_expired()
            raise
        except XhsPublishError:
            raise
        except Exception:
            raise XhsPublishError() from None

        try:
            return self._persist_result(job_id, platform_post_id)
        except XhsPublishError:
            raise
        except SQLAlchemyError:
            # A confirmed browser outcome without a durable record must be reconciled.
            raise XhsPublishUnknownError() from None

    def fetch_metrics(self, platform_post_id: str) -> Metrics:
        raise NotImplementedError("XHS metrics collection is not implemented")

    def _cipher(self) -> CredentialCipher:
        return CredentialCipher(Settings().credential_key)

    def _storage_state(self) -> dict:
        with self._session_factory() as session:
            secrets = CredentialRepository(session, self._cipher()).get_secrets(
                self._account_name
            )
        if (
            secrets is None
            or secrets.platform is not Platform.XHS
            or secrets.storage_state is None
        ):
            raise XhsSessionExpiredError()
        return secrets.storage_state

    def _existing_record(self, job_id: str) -> PublishRecordRow | None:
        with self._session_factory() as session:
            return session.scalar(
                select(PublishRecordRow).where(PublishRecordRow.job_id == job_id)
            )

    def _persist_result(self, job_id: str, platform_post_id: str) -> PublishResult:
        with self._session_factory() as session:
            record = PublishRecordRow(
                job_id=job_id,
                platform=self.platform.value,
                platform_post_id=platform_post_id,
                published_at=datetime.now(timezone.utc),
                metrics_json=Metrics().model_dump_json(),
            )
            session.add(record)
            try:
                session.commit()
            except IntegrityError:
                session.rollback()
                existing = session.scalar(
                    select(PublishRecordRow).where(PublishRecordRow.job_id == job_id)
                )
                if existing is not None:
                    return self._result_from_record(existing)
                raise XhsPublishError() from None
            return self._result_from_record(record)

    def _mark_session_expired(self) -> None:
        try:
            with self._session_factory() as session:
                row = session.get(AccountCredentialRow, self._account_name)
                if row is not None:
                    row.session_status = SessionStatus.EXPIRED.value
                    session.commit()
        except SQLAlchemyError:
            return

    @staticmethod
    def _result_from_record(record: PublishRecordRow) -> PublishResult:
        return PublishResult(
            success=True,
            platform_post_id=record.platform_post_id,
            published_at=record.published_at,
        )
