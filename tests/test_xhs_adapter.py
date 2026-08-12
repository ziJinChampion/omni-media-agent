"""Account-scoped, durable XHS publishing adapter tests."""

from __future__ import annotations

import json
import importlib.util
from datetime import datetime, timezone
from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from fastapi import HTTPException
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker

from apps.api import main as api_main
from apps.api.main import approve_job
from core.accounts.credentials import CredentialRepository
from core.agents import graph, nodes
from core.models import entities
from core.models.entities import (
    AccountCredentialRow,
    Base,
    ContentJobRow,
    PublishRecordRow,
)
from core.models.schemas import (
    AccountConfig,
    DraftContent,
    JobStatus,
    Platform,
    PublishResult,
    SessionStatus,
    Vertical,
)
from core.publishers import xhs
from core.publishers.base import _registry, get_adapter
from core.publishers.xhs import XhsAdapter
from core.publishers.xhs_errors import (
    XhsPublishRejectedError,
    XhsPublishUnknownError,
    XhsSessionExpiredError,
)
from core.security.credentials import CredentialCipher


class RecordingPageDriver:
    def __init__(self, result: str = "note-1") -> None:
        self.result = result
        self.calls: list[tuple[dict, DraftContent, list[Path]]] = []

    def publish(
        self, storage_state: dict, draft: DraftContent, image_paths: list[Path]
    ) -> str:
        self.calls.append((storage_state, draft, image_paths))
        return self.result


class RaisingPageDriver:
    def __init__(self, error: Exception) -> None:
        self.error = error

    def publish(
        self, storage_state: dict, draft: DraftContent, image_paths: list[Path]
    ) -> str:
        raise self.error


class PostSubmitUnknownPageDriver:
    """Controlled page-driver fault used to exercise the durable unknown path."""

    def __init__(self) -> None:
        self.submit_attempted = False

    def publish(
        self, storage_state: dict, draft: DraftContent, image_paths: list[Path]
    ) -> str:
        self.submit_attempted = True
        raise XhsPublishUnknownError("simulated post-submit result")


class ContendingPageDriver:
    def __init__(self, contender: XhsAdapter, session_factory) -> None:
        self._contender = contender
        self._session_factory = session_factory
        self.calls: list[tuple[dict, DraftContent, list[Path]]] = []
        self.claim_status: str | None = None

    def publish(
        self, storage_state: dict, draft: DraftContent, image_paths: list[Path]
    ) -> str:
        self.calls.append((storage_state, draft, image_paths))
        with pytest.raises(XhsPublishUnknownError):
            self._contender.publish(draft, "job-claim")
        with self._session_factory() as session:
            self.claim_status = session.get(ContentJobRow, "job-claim").status
        return "note-winner"


@pytest.fixture(autouse=True)
def clear_adapter_registry() -> None:
    _registry.clear()
    yield
    _registry.clear()


@pytest.fixture()
def session_factory(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'xhs-adapter.db'}")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, expire_on_commit=False)


@pytest.fixture()
def cipher(monkeypatch) -> CredentialCipher:
    key = Fernet.generate_key().decode()
    monkeypatch.setenv("OMNI_CREDENTIAL_KEY", key)
    return CredentialCipher(key)


@pytest.fixture()
def seeded_credentials(session_factory, cipher: CredentialCipher) -> None:
    with session_factory() as session:
        CredentialRepository(session, cipher).upsert(
            "xhs-a",
            Platform.XHS,
            "13800138000",
            storage_state={"cookies": [{"name": "session", "value": "secret"}]},
        )
        CredentialRepository(session, cipher).update_session(
            "xhs-a", {"cookies": [{"name": "session", "value": "secret"}]}
        )
        session.commit()


def _draft() -> DraftContent:
    return DraftContent(
        title="A cat", body="A very good cat", tags=["pets"], image_urls=["https://images.example/cat.jpg"]
    )


def _seed_job(session_factory, job_id: str) -> None:
    with session_factory() as session:
        session.add(
            ContentJobRow(
                id=job_id,
                account_name="xhs-a",
                status=JobStatus.PENDING.value,
                topic="cats",
                state_json="{}",
                judge_json=None,
                error=None,
                retry_count=0,
            )
        )
        session.commit()


def _publish_records(session_factory, job_id: str) -> list[PublishRecordRow]:
    with session_factory() as session:
        return session.scalars(
            select(PublishRecordRow).where(PublishRecordRow.job_id == job_id)
        ).all()


@pytest.fixture()
def downloaded_images(monkeypatch):
    directories: list[Path] = []

    def fake_collect(urls: list[str], target: Path, store: object = None) -> list[Path]:
        assert urls == ["https://images.example/cat.jpg"]
        directories.append(target)
        return [target / "image-1.jpg"]

    monkeypatch.setattr(xhs, "collect_images", fake_collect)
    return directories


def test_xhs_adapter_is_account_scoped() -> None:
    """Caching an XHS adapter by platform alone would mix account sessions."""
    first = get_adapter(Platform.XHS, "xhs-a")
    second = get_adapter(Platform.XHS, "xhs-b")

    assert first is not second
    assert first is get_adapter(Platform.XHS, "xhs-a")


def test_existing_publish_record_skips_browser(
    session_factory, seeded_credentials, downloaded_images
) -> None:
    """Replaying a completed job must return its durable post without another submit."""
    _seed_job(session_factory, "job-1")
    with session_factory() as session:
        session.add(
            PublishRecordRow(
                job_id="job-1",
                platform=Platform.XHS.value,
                platform_post_id="note-1",
                published_at=datetime.now(timezone.utc),
                metrics_json="{}",
            )
        )
        session.commit()
    driver = RecordingPageDriver()

    result = XhsAdapter("xhs-a", session_factory, driver).publish(_draft(), "job-1")

    assert result.success is True
    assert result.platform_post_id == "note-1"
    assert driver.calls == []
    assert downloaded_images == []


def test_successful_publish_inserts_one_record_and_cleans_download_directory(
    session_factory, seeded_credentials, downloaded_images
) -> None:
    """A confirmed submit must be durable while its temporary asset directory is removed."""
    _seed_job(session_factory, "job-2")
    driver = RecordingPageDriver("note-2")

    result = XhsAdapter("xhs-a", session_factory, driver).publish(_draft(), "job-2")

    records = _publish_records(session_factory, "job-2")
    assert result.success is True
    assert result.platform_post_id == "note-2"
    assert [record.platform_post_id for record in records] == ["note-2"]
    assert len(driver.calls) == 1
    assert len(downloaded_images) == 1
    assert not downloaded_images[0].exists()


def test_repeated_successful_publish_uses_the_single_existing_record(
    session_factory, seeded_credentials, downloaded_images
) -> None:
    """Removing the initial record lookup would cause a replay to submit twice."""
    _seed_job(session_factory, "job-3")
    driver = RecordingPageDriver("note-3")
    adapter = XhsAdapter("xhs-a", session_factory, driver)

    first = adapter.publish(_draft(), "job-3")
    second = adapter.publish(_draft(), "job-3")

    assert first.platform_post_id == second.platform_post_id == "note-3"
    assert len(driver.calls) == 1
    assert len(_publish_records(session_factory, "job-3")) == 1


def test_concurrent_claim_allows_only_one_browser_submission(
    session_factory, seeded_credentials, downloaded_images
) -> None:
    """A second worker must lose its database claim before it can submit a post."""
    _seed_job(session_factory, "job-claim")
    losing_driver = RecordingPageDriver("note-loser")
    losing_adapter = XhsAdapter("xhs-a", session_factory, losing_driver)
    winning_driver = ContendingPageDriver(losing_adapter, session_factory)

    result = XhsAdapter("xhs-a", session_factory, winning_driver).publish(
        _draft(), "job-claim"
    )

    assert result.platform_post_id == "note-winner"
    assert len(winning_driver.calls) == 1
    assert losing_driver.calls == []
    assert winning_driver.claim_status == JobStatus.ALERT.value
    assert [record.platform_post_id for record in _publish_records(session_factory, "job-claim")] == ["note-winner"]


def test_claim_token_survives_sessions_and_authorizes_the_original_winner(
    session_factory, seeded_credentials, downloaded_images
) -> None:
    """A loser can alert an unknown claim, but only its persisted owner may finish it."""
    _seed_job(session_factory, "job-token")
    winner = XhsAdapter("xhs-a", session_factory, RecordingPageDriver("note-token"))
    token = winner._claim_job("job-token")
    assert token is not None

    with pytest.raises(XhsPublishUnknownError):
        XhsAdapter("xhs-a", session_factory, RecordingPageDriver()).publish(
            _draft(), "job-token"
        )
    with session_factory() as session:
        alerted = session.get(ContentJobRow, "job-token")
        assert alerted.status == JobStatus.ALERT.value
        assert alerted.publish_claim_token == token

    result = winner._persist_result("job-token", "note-token", token)

    assert result.platform_post_id == "note-token"
    with session_factory() as session:
        completed = session.get(ContentJobRow, "job-token")
        assert completed.status == JobStatus.PUBLISHED.value
        assert completed.publish_claim_token is None


def test_wrong_claim_token_cannot_finish_an_alerted_job(
    session_factory, seeded_credentials, downloaded_images
) -> None:
    """Token mismatch must not create a post or change the claimant's terminal state."""
    _seed_job(session_factory, "job-wrong-token")
    winner = XhsAdapter("xhs-a", session_factory, RecordingPageDriver())
    token = winner._claim_job("job-wrong-token")
    assert token is not None
    winner._finish_claim(
        "job-wrong-token", token, JobStatus.ALERT, XhsPublishUnknownError()
    )

    with pytest.raises(XhsPublishUnknownError):
        winner._persist_result("job-wrong-token", "wrong-note", "not-the-owner")

    assert _publish_records(session_factory, "job-wrong-token") == []
    with session_factory() as session:
        row = session.get(ContentJobRow, "job-wrong-token")
        assert row.status == JobStatus.ALERT.value
        assert row.publish_claim_token == token


def test_claim_owner_can_finish_known_failure_after_a_loser_alerts(
    session_factory, seeded_credentials, downloaded_images
) -> None:
    """A later explicit rejection is authoritative only for the original token holder."""
    _seed_job(session_factory, "job-known-failure")
    owner = XhsAdapter("xhs-a", session_factory, RecordingPageDriver())
    token = owner._claim_job("job-known-failure")
    assert token is not None
    owner._mark_unknown_claim_alert("job-known-failure")

    owner._finish_claim(
        "job-known-failure", token, JobStatus.FAILED, XhsPublishRejectedError()
    )

    with session_factory() as session:
        row = session.get(ContentJobRow, "job-known-failure")
        assert row.status == JobStatus.FAILED.value
        assert row.publish_claim_token is None


@pytest.mark.parametrize(
    "session_status",
    ["missing", "expired", "error", "login_in_progress"],
)
def test_nonvalid_stored_session_never_reaches_browser(
    session_factory,
    seeded_credentials,
    downloaded_images,
    session_status: str,
) -> None:
    """Stale encrypted state alone is not authorization to publish."""
    job_id = f"job-{session_status}"
    _seed_job(session_factory, job_id)
    with session_factory() as session:
        credential = session.get(AccountCredentialRow, "xhs-a")
        assert credential is not None
        credential.session_status = session_status
        session.commit()
    driver = RecordingPageDriver()

    with pytest.raises(XhsSessionExpiredError):
        XhsAdapter("xhs-a", session_factory, driver).publish(_draft(), job_id)

    assert driver.calls == []
    with session_factory() as session:
        assert session.get(AccountCredentialRow, "xhs-a").session_status == "expired"


def test_expired_session_marks_credential_expired(
    session_factory, seeded_credentials, downloaded_images, cipher: CredentialCipher
) -> None:
    """A login redirect must invalidate the stored credential for the operator."""
    _seed_job(session_factory, "job-4")
    driver = RaisingPageDriver(XhsSessionExpiredError("private browser detail"))

    with pytest.raises(XhsSessionExpiredError):
        XhsAdapter("xhs-a", session_factory, driver).publish(_draft(), "job-4")

    with session_factory() as session:
        credential = CredentialRepository(session, cipher).get_public("xhs-a")
    assert credential is not None
    assert credential.session_status.value == "expired"


def test_unknown_outcome_is_not_persisted_as_success_and_alerts_pipeline(
    session_factory, seeded_credentials, downloaded_images, monkeypatch
) -> None:
    """One pipeline attempt must surface a post-submit unknown result safely."""
    _seed_job(session_factory, "job-5")
    driver = PostSubmitUnknownPageDriver()
    adapter = XhsAdapter(
        "xhs-a",
        session_factory,
        driver,
    )

    account = AccountConfig(
        name="xhs-a",
        platform=Platform.XHS,
        vertical=Vertical.CUSTOM,
        keywords=["cats"],
        cron="0 9 * * *",
    )
    monkeypatch.setattr(nodes, "get_adapter", lambda platform, account_name: adapter)
    update = nodes.node_publish({"account": account, "draft": _draft(), "job_id": "job-5"})

    assert driver.submit_attempted is True
    assert _publish_records(session_factory, "job-5") == []
    with session_factory() as session:
        assert session.get(ContentJobRow, "job-5").status == JobStatus.ALERT.value
    assert update["status"] is JobStatus.ALERT
    assert update["error"] == "XHS publish result is unknown; check the creator console"
    assert "simulated post-submit result" not in update["error"]


def test_approval_does_not_insert_a_second_record_when_adapter_already_persisted(
    session_factory
) -> None:
    """The API fallback must recognize a durable adapter record before inserting."""
    account = AccountConfig(
        name="mock-account",
        platform=Platform.MOCK,
        vertical=Vertical.CUSTOM,
        keywords=["cats"],
        cron="0 9 * * *",
        human_review=True,
    )
    state = {"job_id": "job-6", "account": account.model_dump(mode="json"), "draft": _draft().model_dump(mode="json")}
    with session_factory() as session:
        session.add(
            ContentJobRow(
                id="job-6",
                account_name=account.name,
                status=JobStatus.AWAITING_HUMAN.value,
                topic="cats",
                state_json=json.dumps(state),
                judge_json=None,
                error=None,
                retry_count=0,
            )
        )
        session.add(
            PublishRecordRow(
                job_id="job-6",
                platform=Platform.MOCK.value,
                platform_post_id="mock-job-6",
                published_at=datetime.now(timezone.utc),
                metrics_json="{}",
            )
        )
        session.commit()

        response = approve_job("job-6", session)

        assert response["status"] == JobStatus.PUBLISHED.value
        records = session.scalars(
            select(PublishRecordRow).where(PublishRecordRow.job_id == "job-6")
        ).all()
    assert [record.platform_post_id for record in records] == ["mock-job-6"]


def test_approval_preserves_typed_publish_error(session_factory, monkeypatch) -> None:
    """Discarding a typed XHS failure prevents the operator from taking the right action."""
    account = AccountConfig(
        name="mock-account",
        platform=Platform.MOCK,
        vertical=Vertical.CUSTOM,
        keywords=["cats"],
        cron="0 9 * * *",
        human_review=True,
    )
    state = {
        "job_id": "job-api-typed-error",
        "account": account.model_dump(mode="json"),
        "draft": _draft().model_dump(mode="json"),
    }
    with session_factory() as session:
        session.add(
            ContentJobRow(
                id="job-api-typed-error",
                account_name=account.name,
                status=JobStatus.AWAITING_HUMAN.value,
                topic="cats",
                state_json=json.dumps(state),
                judge_json=None,
                error=None,
                retry_count=0,
            )
        )
        session.commit()
        monkeypatch.setattr(
            api_main,
            "node_publish",
            lambda _: {
                "status": JobStatus.FAILED,
                "error": "XHS session expired; sign in again",
            },
        )

        response = approve_job("job-api-typed-error", session)

    assert response["status"] == JobStatus.FAILED.value
    assert response["error"] == "XHS session expired; sign in again"


def test_api_loser_does_not_overwrite_winner_failed_status(
    session_factory, monkeypatch
) -> None:
    """An alert returned by a losing approval must leave a winner's FAILED state intact."""
    account = AccountConfig(
        name="xhs-a",
        platform=Platform.XHS,
        vertical=Vertical.CUSTOM,
        keywords=["cats"],
        cron="0 9 * * *",
        human_review=True,
    )
    state = {
        "job_id": "job-api-loser",
        "account": account.model_dump(mode="json"),
        "draft": _draft().model_dump(mode="json"),
    }
    with session_factory() as session:
        session.add(
            ContentJobRow(
                id="job-api-loser",
                account_name="xhs-a",
                status=JobStatus.AWAITING_HUMAN.value,
                topic="cats",
                state_json=json.dumps(state),
                judge_json=None,
                error=None,
                retry_count=0,
            )
        )
        session.commit()

        def losing_publish(_: dict) -> dict:
            with session_factory() as winner_session:
                winner = winner_session.get(ContentJobRow, "job-api-loser")
                winner.status = JobStatus.FAILED.value
                winner.error = "XHS rejected the post"
                winner_session.commit()
            return {"status": JobStatus.ALERT, "error": "publish requires manual review"}

        monkeypatch.setattr(api_main, "node_publish", losing_publish)
        response = approve_job("job-api-loser", session)

    assert response["status"] == JobStatus.FAILED.value
    with session_factory() as session:
        row = session.get(ContentJobRow, "job-api-loser")
        assert row.status == JobStatus.FAILED.value
        state_after = json.loads(row.state_json)
        assert state_after["status"] == JobStatus.FAILED.value
        assert state_after["error"] == "XHS rejected the post"


def test_api_loser_state_uses_winner_published_result(
    session_factory, monkeypatch
) -> None:
    """Approval state must report the winner's post rather than the loser's alert."""
    account = AccountConfig(
        name="xhs-a",
        platform=Platform.XHS,
        vertical=Vertical.CUSTOM,
        keywords=["cats"],
        cron="0 9 * * *",
        human_review=True,
    )
    state = {
        "job_id": "job-api-published",
        "account": account.model_dump(mode="json"),
        "draft": _draft().model_dump(mode="json"),
    }
    with session_factory() as session:
        session.add(
            ContentJobRow(
                id="job-api-published",
                account_name="xhs-a",
                status=JobStatus.AWAITING_HUMAN.value,
                topic="cats",
                state_json=json.dumps(state),
                judge_json=None,
                error=None,
                retry_count=0,
            )
        )
        session.commit()

        def losing_publish(_: dict) -> dict:
            with session_factory() as winner_session:
                winner = winner_session.get(ContentJobRow, "job-api-published")
                winner.status = JobStatus.PUBLISHED.value
                winner.error = None
                winner_session.add(
                    PublishRecordRow(
                        job_id="job-api-published",
                        platform=Platform.XHS.value,
                        platform_post_id="winner-note",
                        published_at=datetime.now(timezone.utc),
                        metrics_json="{}",
                    )
                )
                winner_session.commit()
            return {"status": JobStatus.ALERT, "error": "loser unknown"}

        monkeypatch.setattr(api_main, "node_publish", losing_publish)
        response = approve_job("job-api-published", session)

    assert response["status"] == JobStatus.PUBLISHED.value
    with session_factory() as session:
        state_after = json.loads(
            session.get(ContentJobRow, "job-api-published").state_json
        )
    assert state_after["status"] == JobStatus.PUBLISHED.value
    assert state_after["error"] is None
    assert state_after["publish_result"]["platform_post_id"] == "winner-note"


@pytest.mark.parametrize(
    ("winner_status", "winner_error", "winner_post_id"),
    [
        (JobStatus.PUBLISHED, None, "graph-winner-note"),
        (JobStatus.FAILED, "XHS rejected the post", None),
    ],
)
def test_run_job_reconciles_loser_state_to_authoritative_xhs_outcome(
    session_factory,
    monkeypatch,
    winner_status: JobStatus,
    winner_error: str | None,
    winner_post_id: str | None,
) -> None:
    """The persisted graph state must agree with the claim owner's durable outcome."""
    account = AccountConfig(
        name="xhs-a",
        platform=Platform.XHS,
        vertical=Vertical.CUSTOM,
        keywords=["cats"],
        cron="0 9 * * *",
    )

    class LosingPipeline:
        def stream(self, initial_state, config, stream_mode):
            with session_factory() as winner_session:
                winner = winner_session.get(ContentJobRow, initial_state["job_id"])
                winner.status = winner_status.value
                winner.error = winner_error
                if winner_post_id is not None:
                    winner_session.add(
                        PublishRecordRow(
                            job_id=initial_state["job_id"],
                            platform=Platform.XHS.value,
                            platform_post_id=winner_post_id,
                            published_at=datetime.now(timezone.utc),
                            metrics_json="{}",
                        )
                    )
                winner_session.commit()
            yield {"publish": {"status": JobStatus.ALERT, "error": "loser unknown"}}

        def get_state(self, config):
            raise RuntimeError("this pipeline double keeps no checkpoint")

    monkeypatch.setattr(graph, "get_session", session_factory)
    monkeypatch.setattr(graph, "init_db", lambda: None)
    monkeypatch.setattr(graph, "build_pipeline", lambda: LosingPipeline())

    graph.run_job(account, "job-graph-state")

    with session_factory() as session:
        row = session.get(ContentJobRow, "job-graph-state")
        state_after = json.loads(row.state_json)
    assert row.status == winner_status.value
    assert state_after["status"] == winner_status.value
    assert state_after["error"] == winner_error
    if winner_post_id is not None:
        assert state_after["publish_result"]["platform_post_id"] == winner_post_id
    else:
        assert "publish_result" not in state_after


def _seed_failed_xhs_job(session_factory, job_id: str) -> None:
    account = AccountConfig(
        name="xhs-a",
        platform=Platform.XHS,
        vertical=Vertical.CUSTOM,
        keywords=["cats"],
        cron="0 9 * * *",
    )
    state = {
        "job_id": job_id,
        "account": account.model_dump(mode="json"),
        "draft": _draft().model_dump(mode="json"),
    }
    with session_factory() as session:
        session.add(
            ContentJobRow(
                id=job_id,
                account_name="xhs-a",
                status=JobStatus.FAILED.value,
                topic="cats",
                state_json=json.dumps(state),
                judge_json=None,
                error="XHS session expired; sign in again",
                retry_count=0,
            )
        )
        session.commit()


def test_retry_republishes_an_expired_session_job_once_signed_in_again(
    session_factory, seeded_credentials, downloaded_images
) -> None:
    """The whole point of the retry: a job that only failed because the session
    lapsed must be publishable from its existing draft after a re-login."""
    _seed_failed_xhs_job(session_factory, "job-retry-ok")
    driver = RecordingPageDriver("note-retry")
    _registry[(Platform.XHS, "xhs-a")] = XhsAdapter("xhs-a", session_factory, driver)

    with session_factory() as session:
        response = api_main.retry_job("job-retry-ok", session)

    assert response["status"] == JobStatus.PUBLISHED.value
    assert response["retry_count"] == 1
    assert response["error"] is None
    assert len(driver.calls) == 1
    records = _publish_records(session_factory, "job-retry-ok")
    assert [record.platform_post_id for record in records] == ["note-retry"]


def test_retry_stops_before_the_browser_when_the_session_is_still_expired(
    session_factory, seeded_credentials, downloaded_images
) -> None:
    """Retrying into a second session failure tells the operator nothing; naming
    the account that needs a login does."""
    _seed_failed_xhs_job(session_factory, "job-retry-expired")
    with session_factory() as session:
        credential = session.get(AccountCredentialRow, "xhs-a")
        credential.session_status = SessionStatus.EXPIRED.value
        session.commit()
    driver = RecordingPageDriver()
    _registry[(Platform.XHS, "xhs-a")] = XhsAdapter("xhs-a", session_factory, driver)

    with session_factory() as session:
        with pytest.raises(HTTPException) as raised:
            api_main.retry_job("job-retry-expired", session)

        row = session.get(ContentJobRow, "job-retry-expired")
        assert row.status == JobStatus.FAILED.value
        assert row.retry_count == 0

    assert raised.value.status_code == 409
    assert "sign in again" in raised.value.detail
    assert driver.calls == []


def test_conflict_safe_publish_record_reloads_the_concurrent_winner(session_factory) -> None:
    """A fallback insert race must return the winner instead of leaking IntegrityError."""
    _seed_job(session_factory, "job-race")
    injected = False

    @event.listens_for(session_factory.class_, "before_flush")
    def add_concurrent_winner(session, flush_context, instances) -> None:
        nonlocal injected
        if injected:
            return
        injected = True
        with session_factory() as concurrent_session:
            concurrent_session.add(
                PublishRecordRow(
                    job_id="job-race",
                    platform=Platform.MOCK.value,
                    platform_post_id="winner-note",
                    published_at=datetime.now(timezone.utc),
                    metrics_json="{}",
                )
            )
            concurrent_session.commit()

    try:
        with session_factory() as session:
            record = entities.ensure_publish_record(
                session,
                job_id="job-race",
                platform=Platform.MOCK.value,
                platform_post_id="loser-note",
                published_at=datetime.now(timezone.utc),
                metrics_json="{}",
            )
            session.commit()
    finally:
        event.remove(session_factory.class_, "before_flush", add_concurrent_winner)

    assert record.platform_post_id == "winner-note"
    assert [item.platform_post_id for item in _publish_records(session_factory, "job-race")] == ["winner-note"]


def test_publish_record_unique_migration_rejects_historical_duplicates() -> None:
    """A migration must stop with an actionable error instead of silently discarding posts."""
    migration_path = Path(__file__).parents[1] / "alembic/versions/20260804_0005_publish_job_unique.py"
    spec = importlib.util.spec_from_file_location("publish_job_unique", migration_path)
    assert spec is not None and spec.loader is not None
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        connection.exec_driver_sql("CREATE TABLE publish_records (job_id VARCHAR(36))")
        connection.exec_driver_sql("INSERT INTO publish_records (job_id) VALUES ('duplicate-job'), ('duplicate-job')")
        with pytest.raises(RuntimeError, match="duplicate publish records"):
            migration._raise_if_duplicate_job_ids(connection)
