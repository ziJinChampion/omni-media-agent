"""Durable job progress: persist a status the console can actually read.

The pipeline used to keep every intermediate status inside the LangGraph
checkpoint and only touch ``content_jobs`` when the run finished, so a job that
was busy researching or drafting for minutes still read as ``pending``. This
module writes each transition through to the database as it happens and keeps
an append-only ``job_status_events`` log behind it.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Callable

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from core.models.db import get_session
from core.models.entities import ContentJobRow, JobStatusEventRow
from core.models.schemas import JobStatus

logger = logging.getLogger(__name__)

# Terminal statuses are written by whoever actually owns the outcome — the
# publish adapter that holds the claim, or the final reconciliation in run_job.
# Progress reporting may reach one, but never move between two.
_TERMINAL_STATUSES = frozenset(
    {JobStatus.PUBLISHED.value, JobStatus.FAILED.value, JobStatus.ALERT.value}
)


class JobProgressRecorder:
    """Write a job's status transitions through to the database as they happen.

    Progress reporting must never be able to fail a job, so every database
    error here is logged and swallowed.
    """

    def __init__(
        self,
        job_id: str,
        session_factory: Callable[[], Session] = get_session,
    ) -> None:
        self._job_id = job_id
        self._session_factory = session_factory

    def record(
        self,
        status: JobStatus | str,
        *,
        note: str | None = None,
        error: str | None = None,
    ) -> None:
        """Persist one transition.

        ``note`` labels the pipeline stage that produced it; several stages map
        onto the same :class:`JobStatus`, so an unlabelled transition that
        repeats the last recorded status is dropped rather than logged twice.
        """
        status_value = status.value if isinstance(status, JobStatus) else str(status)
        try:
            with self._session_factory() as session:
                row = session.get(ContentJobRow, self._job_id)
                if row is None or not self._may_write(row, status_value):
                    return

                if self._should_log(session, status_value, note):
                    session.add(
                        JobStatusEventRow(
                            job_id=self._job_id,
                            status=status_value,
                            note=note,
                            error=error,
                            created_at=datetime.now(timezone.utc),
                        )
                    )
                if row.status != status_value or row.error != error:
                    row.status = status_value
                    row.error = error
                    row.updated_at = datetime.now(timezone.utc)
                session.commit()
        except SQLAlchemyError:
            logger.warning(
                "progress %s: could not record status=%s", self._job_id, status_value,
                exc_info=True,
            )

    def _may_write(self, row: ContentJobRow, status_value: str) -> bool:
        """Refuse to overwrite an outcome this recorder does not own.

        A claimed or already-settled job was decided by the publish adapter that
        won the claim; a pipeline worker reporting on it is stale by definition,
        so its view must not overwrite the durable one.
        """
        if row.status == status_value:
            return True
        if row.status in _TERMINAL_STATUSES:
            return False
        return row.publish_claim_token is None

    def _should_log(self, session: Session, status_value: str, note: str | None) -> bool:
        if note is not None:
            return True
        latest = session.scalar(
            select(JobStatusEventRow.status)
            .where(JobStatusEventRow.job_id == self._job_id)
            .order_by(JobStatusEventRow.id.desc())
            .limit(1)
        )
        return latest != status_value
