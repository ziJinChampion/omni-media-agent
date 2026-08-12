"""Account-scoped XHS publishing adapter with durable job idempotency."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Callable

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from core.accounts.credentials import CredentialRepository
from core.config import Settings
from core.models.db import get_session
from core.models.entities import (
    AccountCredentialRow,
    ContentJobRow,
    PublishRecordRow,
    ensure_publish_record,
)
from core.models.schemas import (
    DraftContent,
    JobStatus,
    Metrics,
    Platform,
    PublishResult,
    SessionStatus,
)
from core.publishers.xhs_assets import collect_images
from core.publishers.xhs_errors import (
    XhsPublishError,
    XhsPublishUnknownError,
    XhsSessionExpiredError,
)
from core.publishers.xhs_page import PlaywrightXhsPageDriver, XhsPageDriver
from core.security.credentials import CredentialCipher
from core.storage.objects import get_object_store


# The pipeline now persists PUBLISHING before the publish node runs, so an
# unclaimed job legitimately reaches the adapter in any pre-publish status.
# Mutual exclusion therefore rests on the claim token rather than the status.
_CLAIMABLE_STATUSES = (
    JobStatus.PENDING.value,
    JobStatus.AWAITING_HUMAN.value,
    JobStatus.PUBLISHING.value,
)


class XhsAdapter:
    """Publish for one XHS account, using a committed job claim as the gate."""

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
        """Publish once per job; a losing claim never reaches the page driver."""
        try:
            existing = self._existing_record(job_id)
        except SQLAlchemyError:
            raise XhsPublishError() from None
        if existing is not None:
            return self._result_from_record(existing)

        claim_token = self._claim_job(job_id)
        if claim_token is None:
            existing = self._existing_record(job_id)
            if existing is not None:
                return self._result_from_record(existing)
            # A live or crashed claimant may already have submitted the post.
            self._mark_unknown_claim_alert(job_id)
            raise XhsPublishUnknownError()

        try:
            storage_state = self._storage_state()
            with TemporaryDirectory(prefix="omni-xhs-") as directory:
                image_paths = collect_images(
                    draft.image_urls,
                    target=Path(directory),
                    store=get_object_store(),
                )
                platform_post_id = self._page_driver.publish(
                    storage_state, draft, image_paths
                )
        except XhsSessionExpiredError as exc:
            self._mark_session_expired()
            self._finish_claim(job_id, claim_token, JobStatus.FAILED, exc)
            raise
        except XhsPublishUnknownError as exc:
            self._finish_claim(job_id, claim_token, JobStatus.ALERT, exc)
            raise
        except XhsPublishError as exc:
            self._finish_claim(job_id, claim_token, JobStatus.FAILED, exc)
            raise
        except Exception:
            failure = XhsPublishError()
            self._finish_claim(job_id, claim_token, JobStatus.FAILED, failure)
            raise failure from None

        try:
            return self._persist_result(job_id, platform_post_id, claim_token)
        except XhsPublishUnknownError as exc:
            self._finish_claim(job_id, claim_token, JobStatus.ALERT, exc)
            raise
        except XhsPublishError as exc:
            self._finish_claim(job_id, claim_token, JobStatus.FAILED, exc)
            raise
        except SQLAlchemyError:
            unknown = XhsPublishUnknownError()
            self._finish_claim(job_id, claim_token, JobStatus.ALERT, unknown)
            raise unknown from None

    def fetch_metrics(self, platform_post_id: str) -> Metrics:
        raise NotImplementedError("XHS metrics collection is not implemented")

    def _cipher(self) -> CredentialCipher:
        return CredentialCipher(Settings().credential_key)

    def _storage_state(self) -> dict:
        with self._session_factory() as session:
            row = session.get(AccountCredentialRow, self._account_name)
            if (
                row is None
                or row.platform != self.platform.value
                or row.session_status != SessionStatus.VALID.value
            ):
                raise XhsSessionExpiredError()
            secrets = CredentialRepository(session, self._cipher()).get_secrets(
                self._account_name
            )
        if secrets is None or secrets.storage_state is None:
            raise XhsSessionExpiredError()
        return secrets.storage_state

    def _existing_record(self, job_id: str) -> PublishRecordRow | None:
        with self._session_factory() as session:
            return session.scalar(
                select(PublishRecordRow).where(PublishRecordRow.job_id == job_id)
            )

    def _claim_job(self, job_id: str) -> str | None:
        claim_token = str(uuid.uuid4())
        claimed_at = datetime.now(timezone.utc)
        with self._session_factory() as session:
            claim = session.execute(
                update(ContentJobRow)
                .where(
                    ContentJobRow.id == job_id,
                    ContentJobRow.publish_claim_token.is_(None),
                    ContentJobRow.status.in_(_CLAIMABLE_STATUSES),
                )
                .values(
                    status=JobStatus.PUBLISHING.value,
                    error=None,
                    publish_claim_token=claim_token,
                    publish_claimed_at=claimed_at,
                    updated_at=claimed_at,
                )
            )
            session.commit()
            return claim_token if claim.rowcount == 1 else None

    def _persist_result(
        self, job_id: str, platform_post_id: str, claim_token: str
    ) -> PublishResult:
        with self._session_factory() as session:
            owner = session.scalar(
                select(ContentJobRow).where(
                    ContentJobRow.id == job_id,
                    ContentJobRow.publish_claim_token == claim_token,
                    ContentJobRow.status.in_(
                        (JobStatus.PUBLISHING.value, JobStatus.ALERT.value)
                    ),
                )
            )
            if owner is None:
                raise XhsPublishUnknownError()
            try:
                record = ensure_publish_record(
                    session,
                    job_id=job_id,
                    platform=self.platform.value,
                    platform_post_id=platform_post_id,
                    published_at=datetime.now(timezone.utc),
                    metrics_json=Metrics().model_dump_json(),
                )
            except IntegrityError:
                session.rollback()
                existing = session.scalar(
                    select(PublishRecordRow).where(PublishRecordRow.job_id == job_id)
                )
                if existing is not None:
                    return self._result_from_record(existing)
                raise XhsPublishUnknownError() from None

            completed = session.execute(
                update(ContentJobRow)
                .where(
                    ContentJobRow.id == job_id,
                    ContentJobRow.publish_claim_token == claim_token,
                    ContentJobRow.status.in_(
                        (JobStatus.PUBLISHING.value, JobStatus.ALERT.value)
                    ),
                )
                .values(
                    status=JobStatus.PUBLISHED.value,
                    error=None,
                    publish_claim_token=None,
                    publish_claimed_at=None,
                    updated_at=datetime.now(timezone.utc),
                )
            )
            if completed.rowcount != 1:
                session.rollback()
                raise XhsPublishUnknownError()
            try:
                session.commit()
            except SQLAlchemyError:
                session.rollback()
                raise XhsPublishUnknownError() from None
            return self._result_from_record(record)

    def _finish_claim(
        self, job_id: str, claim_token: str, status: JobStatus, error: XhsPublishError
    ) -> None:
        values: dict[str, object] = {
            "status": status.value,
            "error": error.safe_message,
            "updated_at": datetime.now(timezone.utc),
        }
        if status is not JobStatus.ALERT:
            values["publish_claim_token"] = None
            values["publish_claimed_at"] = None
        try:
            with self._session_factory() as session:
                session.execute(
                    update(ContentJobRow)
                    .where(
                        ContentJobRow.id == job_id,
                        ContentJobRow.publish_claim_token == claim_token,
                        ContentJobRow.status.in_(
                            (JobStatus.PUBLISHING.value, JobStatus.ALERT.value)
                        ),
                    )
                    .values(**values)
                )
                session.commit()
        except SQLAlchemyError:
            return

    def _mark_unknown_claim_alert(self, job_id: str) -> None:
        """Surface a contested claim without taking ownership away from its winner."""
        try:
            with self._session_factory() as session:
                session.execute(
                    update(ContentJobRow)
                    .where(
                        ContentJobRow.id == job_id,
                        ContentJobRow.status.in_(
                            (JobStatus.PUBLISHING.value, JobStatus.ALERT.value)
                        ),
                    )
                    .values(
                        status=JobStatus.ALERT.value,
                        error=XhsPublishUnknownError().safe_message,
                        updated_at=datetime.now(timezone.utc),
                    )
                )
                session.commit()
        except SQLAlchemyError:
            return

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
