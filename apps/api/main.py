"""FastAPI admin API for omni-media-agent (SPEC §3.11)."""

from __future__ import annotations

import json
import logging
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from enum import Enum
from typing import Any

from apscheduler.triggers.cron import CronTrigger
from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Query, Response, status
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from core.accounts.repository import AccountAlreadyExistsError, AccountRepository
from core.agents.graph import run_job
from core.agents.nodes import node_publish
from core.config import get_settings
from core.models.db import init_db
from core.models.entities import (
    ContentJobRow,
    JobStatusEventRow,
    PublishRecordRow,
    ensure_publish_record,
)
from core.models.schemas import (
    AccountConfig,
    DraftContent,
    JobStatus,
    JudgeScore,
    Material,
    Metrics,
    Platform,
    PostLanguage,
    PublishResult,
    Vertical,
)
from core.publishers.base import get_adapter

from apps.api import account_credentials
from apps.api.deps import get_db

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield


app = FastAPI(title="omni-media-agent", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=list(get_settings().cors_origins),
    allow_credentials=False,
    allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type"],
)
app.include_router(account_credentials.router)


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _jsonable(value: Any) -> Any:
    """Fallback serializer for state_json round-trips."""
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, datetime):
        return value.isoformat()
    raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")


def _dump_state(state: dict[str, Any]) -> str:
    return json.dumps(state, ensure_ascii=False, default=_jsonable)


def _rehydrate_state(state: dict[str, Any]) -> dict[str, Any]:
    """Turn JSON-decoded state fields back into DTOs expected by the nodes."""
    if isinstance(state.get("account"), dict):
        state["account"] = AccountConfig.model_validate(state["account"])
    if isinstance(state.get("draft"), dict):
        state["draft"] = DraftContent.model_validate(state["draft"])
    if isinstance(state.get("materials"), list):
        state["materials"] = [
            Material.model_validate(m) if isinstance(m, dict) else m
            for m in state["materials"]
        ]
    if isinstance(state.get("judge"), dict):
        state["judge"] = JudgeScore.model_validate(state["judge"])
    return state


def _reconcile_xhs_state(
    state: dict[str, Any], row: ContentJobRow, session: Session
) -> dict[str, Any]:
    """Use the claimant's durable result rather than a losing approval update."""
    reconciled = dict(state)
    reconciled["status"] = JobStatus(row.status)
    reconciled["error"] = row.error
    if row.status == JobStatus.PUBLISHED.value:
        record = session.scalar(
            select(PublishRecordRow).where(PublishRecordRow.job_id == row.id)
        )
        if record is not None:
            reconciled["publish_result"] = PublishResult(
                success=True,
                platform_post_id=record.platform_post_id,
                published_at=record.published_at,
            )
        else:
            reconciled.pop("publish_result", None)
    else:
        reconciled.pop("publish_result", None)
    return reconciled


def _iso_utc(value: datetime | None) -> str | None:
    """Timestamps are stored naive in UTC; publish the offset so browsers do not
    read them as local time."""
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat()


_STATE_KEYS = ("topic", "materials", "draft", "judge", "publish_result")


def _public_state(state: dict[str, Any]) -> dict[str, Any]:
    """A job that failed early never wrote most of its state. Publish every
    documented key anyway so the console never reads an absent field."""
    public = dict(state)
    for key in _STATE_KEYS:
        public.setdefault(key, None)
    if not isinstance(public["materials"], list):
        public["materials"] = []
    return public


def _legacy_job_history(row: ContentJobRow) -> list[dict[str, Any]]:
    """Replay what a job predating job_status_events can still prove: its
    creation and its latest transition."""
    history: list[dict[str, Any]] = []
    created = _iso_utc(row.created_at)
    if created is not None:
        history.append(
            {"status": JobStatus.PENDING.value, "at": created, "note": "任务创建"}
        )
    updated = _iso_utc(row.updated_at)
    if updated is not None and row.status != JobStatus.PENDING.value:
        history.append({"status": row.status, "at": updated})
    return history


def _job_history(session: Session, row: ContentJobRow) -> list[dict[str, Any]]:
    events = session.scalars(
        select(JobStatusEventRow)
        .where(JobStatusEventRow.job_id == row.id)
        .order_by(JobStatusEventRow.id)
    ).all()
    if not events:
        return _legacy_job_history(row)
    return [
        {
            "status": event.status,
            "at": _iso_utc(event.created_at),
            "note": event.note,
            "error": event.error,
        }
        for event in events
    ]


def _record_event(
    session: Session,
    row: ContentJobRow,
    *,
    note: str | None = None,
    error: str | None = None,
) -> None:
    """Append the row's current status to its transition log."""
    session.add(
        JobStatusEventRow(
            job_id=row.id,
            status=row.status,
            note=note,
            error=error if error is not None else row.error,
            created_at=datetime.now(timezone.utc),
        )
    )


def _job_summary(row: ContentJobRow) -> dict[str, Any]:
    return {
        "job_id": row.id,
        "account_name": row.account_name,
        "status": row.status,
        "topic": row.topic,
        "error": row.error,
        "retry_count": row.retry_count,
        "created_at": _iso_utc(row.created_at),
        "updated_at": _iso_utc(row.updated_at),
    }


def _get_job_or_404(session: Session, job_id: str) -> ContentJobRow:
    row = session.get(ContentJobRow, job_id)
    if row is None:
        raise HTTPException(status_code=404, detail=f"job {job_id} not found")
    return row


class AccountCreateRequest(BaseModel):
    """Operator-supplied account definition."""

    name: str = Field(min_length=1, max_length=128)
    platform: Platform
    vertical: Vertical
    keywords: list[str] = Field(min_length=1)
    cron: str
    style_prompt: str = ""
    human_review: bool = False
    max_posts_per_day: int = Field(default=1, ge=1, le=50)
    language: PostLanguage = PostLanguage.ZH

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str) -> str:
        """Names address accounts in URLs and job rows, so keep them opaque-safe."""
        name = value.strip()
        if not name:
            raise ValueError("name must not be blank")
        if any(char.isspace() for char in name) or "/" in name or "\\" in name:
            raise ValueError("name must not contain whitespace or slashes")
        return name

    @field_validator("keywords")
    @classmethod
    def _validate_keywords(cls, value: list[str]) -> list[str]:
        keywords = [keyword.strip() for keyword in value if keyword.strip()]
        if not keywords:
            raise ValueError("at least one keyword is required")
        return keywords

    @field_validator("cron")
    @classmethod
    def _validate_cron(cls, value: str) -> str:
        """Reject a cron the scheduler could not register later."""
        cron = value.strip()
        try:
            CronTrigger.from_crontab(cron)
        except ValueError as exc:
            raise ValueError("cron must be a valid 5-field expression") from exc
        return cron

    def to_config(self) -> AccountConfig:
        return AccountConfig.model_validate(self.model_dump())


class AccountUpdateRequest(BaseModel):
    """Fields an operator may change on an account that already has history."""

    language: PostLanguage


def _require_awaiting_human(row: ContentJobRow) -> None:
    if JobStatus(row.status) is not JobStatus.AWAITING_HUMAN:
        raise HTTPException(
            status_code=409,
            detail=f"job {row.id} is {row.status}, expected {JobStatus.AWAITING_HUMAN.value}",
        )


# ---------------------------------------------------------------------------
# endpoints
# ---------------------------------------------------------------------------


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/accounts")
def list_accounts(session: Session = Depends(get_db)) -> list[AccountConfig]:
    return AccountRepository(session).list_all()


@app.post("/accounts", status_code=status.HTTP_201_CREATED)
def create_account(
    payload: AccountCreateRequest, session: Session = Depends(get_db)
) -> AccountConfig:
    try:
        account = AccountRepository(session).create(payload.to_config())
    except AccountAlreadyExistsError:
        raise HTTPException(
            status_code=409, detail=f"account {payload.name} already exists"
        ) from None
    session.commit()
    return account


@app.patch("/accounts/{name}")
def update_account(
    name: str, payload: AccountUpdateRequest, session: Session = Depends(get_db)
) -> AccountConfig:
    """Switch an existing account's post language without recreating it."""
    account = AccountRepository(session).set_language(name, payload.language)
    if account is None:
        raise HTTPException(status_code=404, detail=f"account {name} not found")
    session.commit()
    return account


@app.delete("/accounts/{name}", status_code=status.HTTP_204_NO_CONTENT)
def delete_account(name: str, session: Session = Depends(get_db)) -> Response:
    """Remove an account together with any stored platform session."""
    if not AccountRepository(session).delete(name):
        raise HTTPException(status_code=404, detail=f"account {name} not found")
    session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@app.post("/accounts/{name}/trigger")
def trigger_account(
    name: str,
    background_tasks: BackgroundTasks,
    session: Session = Depends(get_db),
) -> dict[str, str]:
    account = AccountRepository(session).get(name)
    if account is None:
        raise HTTPException(status_code=404, detail=f"account {name} not found")
    job_id = str(uuid.uuid4())
    background_tasks.add_task(run_job, account, job_id)
    return {"job_id": job_id}


@app.get("/jobs")
def list_jobs(
    account: str | None = Query(default=None),
    status: JobStatus | None = Query(default=None),
    limit: int = Query(default=20, ge=1, le=500),
    session: Session = Depends(get_db),
) -> list[dict[str, Any]]:
    stmt = select(ContentJobRow).order_by(ContentJobRow.created_at.desc()).limit(limit)
    if account is not None:
        stmt = stmt.where(ContentJobRow.account_name == account)
    if status is not None:
        stmt = stmt.where(ContentJobRow.status == status.value)
    return [_job_summary(row) for row in session.scalars(stmt).all()]


@app.get("/jobs/{job_id}")
def get_job(job_id: str, session: Session = Depends(get_db)) -> dict[str, Any]:
    row = _get_job_or_404(session, job_id)
    state = json.loads(row.state_json) if row.state_json else {}
    judge = json.loads(row.judge_json) if row.judge_json else None
    return {
        **_job_summary(row),
        "judge": judge,
        "state": _public_state(state),
        "history": _job_history(session, row),
    }


def _publish_job(
    session: Session, row: ContentJobRow, *, note: str
) -> dict[str, Any]:
    """Run the publish node for one job and persist whatever it produced."""
    state = _rehydrate_state(json.loads(row.state_json)) if row.state_json else {}
    state.setdefault("job_id", row.id)
    try:
        update = node_publish(state)  # equivalent of the publish pipeline node
    except Exception:  # state 不完整或平台 adapter 未实现（xhs/douyin）
        row.status = JobStatus.FAILED.value
        row.error = "publish failed"
        row.updated_at = datetime.now(timezone.utc)
        _record_event(session, row, note=note)
        session.commit()
        raise HTTPException(status_code=422, detail=row.error) from None
    state.update(update)

    account = state.get("account")
    platform = account.platform if account is not None else None
    is_xhs = platform is Platform.XHS
    if is_xhs:
        session.refresh(row)

    publish_result = update.get("publish_result")
    if publish_result is not None and publish_result.success:
        if not is_xhs or row.status != JobStatus.PUBLISHING.value:
            row.status = JobStatus.PUBLISHED.value
        row.error = None
        platform_value = platform.value if isinstance(platform, Enum) else platform
        ensure_publish_record(
            session,
            job_id=row.id,
            platform=platform_value,
            platform_post_id=publish_result.platform_post_id,
            published_at=publish_result.published_at or datetime.now(timezone.utc),
            metrics_json=Metrics().model_dump_json(),
        )
    elif update.get("status") is JobStatus.ALERT:
        if not is_xhs or row.status not in {
            JobStatus.PUBLISHING.value,
            JobStatus.PUBLISHED.value,
            JobStatus.FAILED.value,
            JobStatus.ALERT.value,
        }:
            row.status = JobStatus.ALERT.value
            row.error = update.get("error") or "publish requires manual review"
    else:
        if not is_xhs or row.status != JobStatus.PUBLISHING.value:
            row.status = JobStatus.FAILED.value
            row.error = update.get("error") or (
                publish_result.error if publish_result is not None else "publish failed"
            )

    if is_xhs and row.status in {
        JobStatus.PUBLISHED.value,
        JobStatus.FAILED.value,
        JobStatus.ALERT.value,
    }:
        state = _reconcile_xhs_state(state, row, session)
    row.state_json = _dump_state(state)
    row.updated_at = datetime.now(timezone.utc)
    _record_event(session, row, note=note)
    session.commit()
    return {**_job_summary(row), "publish_result": update.get("publish_result")}


@app.post("/jobs/{job_id}/approve")
def approve_job(job_id: str, session: Session = Depends(get_db)) -> dict[str, Any]:
    """Human approval: re-run the publish node for an AWAITING_HUMAN job."""
    row = _get_job_or_404(session, job_id)
    _require_awaiting_human(row)
    return _publish_job(session, row, note="人工通过")


@app.post("/jobs/{job_id}/reject")
def reject_job(job_id: str, session: Session = Depends(get_db)) -> dict[str, Any]:
    row = _get_job_or_404(session, job_id)
    _require_awaiting_human(row)
    row.status = JobStatus.FAILED.value
    row.error = "rejected by human"
    row.updated_at = datetime.now(timezone.utc)
    _record_event(session, row, note="人工拒绝")
    session.commit()
    return _job_summary(row)


def _require_retryable(session: Session, row: ContentJobRow) -> None:
    """A retry must never be able to post the same draft twice."""
    published = session.scalar(
        select(PublishRecordRow).where(PublishRecordRow.job_id == row.id)
    )
    if published is not None:
        raise HTTPException(
            status_code=409, detail=f"job {row.id} has already been published"
        )
    if row.status == JobStatus.ALERT.value:
        raise HTTPException(
            status_code=409,
            detail=(
                f"job {row.id} ended with an unknown publish result; check the "
                "creator console for a live post before retrying"
            ),
        )
    if row.status != JobStatus.FAILED.value:
        raise HTTPException(
            status_code=409,
            detail=f"job {row.id} is {row.status}, expected {JobStatus.FAILED.value}",
        )


def _require_platform_session(state: dict[str, Any]) -> None:
    """Fail a retry early when the account has no session to publish with.

    Retrying straight into a second session-expired failure tells the operator
    nothing; naming the account that needs a login does.
    """
    account = state.get("account")
    if isinstance(account, dict):
        account = AccountConfig.model_validate(account)
    if account is None or account.platform is not Platform.XHS:
        return
    try:
        healthy = get_adapter(Platform.XHS, account.name).check_session()
    except Exception:
        healthy = False
    if not healthy:
        raise HTTPException(
            status_code=409,
            detail=(
                f"account {account.name} has no valid XHS session; sign in again "
                "before retrying"
            ),
        )


@app.post("/jobs/{job_id}/retry")
def retry_job(job_id: str, session: Session = Depends(get_db)) -> dict[str, Any]:
    """Republish a failed job from the draft it already produced."""
    row = _get_job_or_404(session, job_id)
    _require_retryable(session, row)

    state = json.loads(row.state_json) if row.state_json else {}
    if not state.get("draft"):
        raise HTTPException(
            status_code=409,
            detail=f"job {job_id} has no draft to republish; trigger a new job instead",
        )
    _require_platform_session(state)

    row.status = JobStatus.PUBLISHING.value
    row.error = None
    row.retry_count += 1
    # The previous attempt may have died holding a claim; a retry is the operator
    # declaring that claim dead.
    row.publish_claim_token = None
    row.publish_claimed_at = None
    row.updated_at = datetime.now(timezone.utc)
    _record_event(session, row, note=f"人工重试发布（第 {row.retry_count} 次）")
    # The adapter claims the job on its own connection, so the reset has to be
    # committed before the publish node runs.
    session.commit()

    return _publish_job(session, row, note="重试发布")
