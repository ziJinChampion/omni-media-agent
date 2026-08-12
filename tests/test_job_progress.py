"""Durable per-stage job progress (content_jobs + job_status_events)."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from core.agents import graph
from core.agents.progress import JobProgressRecorder
from core.models.entities import Base, ContentJobRow, JobStatusEventRow
from core.models.schemas import AccountConfig, JobStatus, Platform, Vertical


@pytest.fixture()
def session_factory(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'progress.db'}")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, expire_on_commit=False)


def _account() -> AccountConfig:
    return AccountConfig(
        name="mock-a",
        platform=Platform.MOCK,
        vertical=Vertical.CUSTOM,
        keywords=["cats"],
        cron="0 9 * * *",
    )


def _seed_job(session_factory, job_id: str, **overrides) -> None:
    values = {
        "id": job_id,
        "account_name": "mock-a",
        "status": JobStatus.PENDING.value,
        "topic": "cats",
        "state_json": "{}",
        "error": None,
        "retry_count": 0,
    }
    values.update(overrides)
    with session_factory() as session:
        session.add(ContentJobRow(**values))
        session.commit()


def _status_of(session_factory, job_id: str) -> str:
    with session_factory() as session:
        return session.get(ContentJobRow, job_id).status


def _events(session_factory, job_id: str) -> list[JobStatusEventRow]:
    with session_factory() as session:
        return list(
            session.scalars(
                select(JobStatusEventRow)
                .where(JobStatusEventRow.job_id == job_id)
                .order_by(JobStatusEventRow.id)
            )
        )


def test_a_running_job_reports_its_stage_before_the_pipeline_finishes(
    session_factory, monkeypatch
) -> None:
    """The console polls content_jobs mid-run; a job that only writes its status
    at the end reads as pending for the whole run."""
    job_id = "job-live"
    observed: list[str] = []

    class ObservedPipeline:
        def stream(self, initial_state, config, stream_mode):
            yield {"research": {"status": JobStatus.RESEARCHING}}
            observed.append(_status_of(session_factory, job_id))
            yield {"draft": {"status": JobStatus.REVIEWING}}
            observed.append(_status_of(session_factory, job_id))

        def get_state(self, config):
            raise RuntimeError("this pipeline double keeps no checkpoint")

    monkeypatch.setattr(graph, "get_session", session_factory)
    monkeypatch.setattr(graph, "init_db", lambda: None)
    monkeypatch.setattr(graph, "build_pipeline", lambda: ObservedPipeline())

    graph.run_job(_account(), job_id)

    assert observed == [JobStatus.RESEARCHING.value, JobStatus.REVIEWING.value]


def test_run_job_logs_the_stage_behind_every_transition(
    session_factory, monkeypatch
) -> None:
    """Several nodes share one JobStatus, so the stage note is the only thing
    telling an operator where a job actually is."""
    job_id = "job-stages"

    class StagedPipeline:
        def stream(self, initial_state, config, stream_mode):
            yield {"discover": {"status": JobStatus.RESEARCHING}}
            yield {"research": {"status": JobStatus.RESEARCHING}}
            yield {"draft": {"status": JobStatus.REVIEWING}}

        def get_state(self, config):
            raise RuntimeError("this pipeline double keeps no checkpoint")

    monkeypatch.setattr(graph, "get_session", session_factory)
    monkeypatch.setattr(graph, "init_db", lambda: None)
    monkeypatch.setattr(graph, "build_pipeline", lambda: StagedPipeline())

    graph.run_job(_account(), job_id)

    logged = [(event.status, event.note) for event in _events(session_factory, job_id)]
    assert logged[:4] == [
        (JobStatus.PENDING.value, "任务创建"),
        (JobStatus.RESEARCHING.value, "选题发现"),
        (JobStatus.RESEARCHING.value, "资料检索"),
        (JobStatus.REVIEWING.value, "初稿生成"),
    ]


def test_a_failing_node_records_the_stage_it_died_in(
    session_factory, monkeypatch
) -> None:
    job_id = "job-boom"

    class ExplodingPipeline:
        def stream(self, initial_state, config, stream_mode):
            yield {"discover": {"status": JobStatus.RESEARCHING}}
            raise RuntimeError("search is down")

        def get_state(self, config):
            raise RuntimeError("this pipeline double keeps no checkpoint")

    monkeypatch.setattr(graph, "get_session", session_factory)
    monkeypatch.setattr(graph, "init_db", lambda: None)
    monkeypatch.setattr(graph, "build_pipeline", lambda: ExplodingPipeline())

    graph.run_job(_account(), job_id)

    events = _events(session_factory, job_id)
    assert [event.status for event in events][-2:] == [
        JobStatus.RESEARCHING.value,
        JobStatus.FAILED.value,
    ]
    assert "search is down" in events[-1].error
    assert _status_of(session_factory, job_id) == JobStatus.FAILED.value


def test_progress_never_walks_back_a_published_job(session_factory) -> None:
    """A losing worker reporting on a job the claim winner already published must
    not undo the published status."""
    job_id = str(uuid.uuid4())
    _seed_job(session_factory, job_id, status=JobStatus.PUBLISHED.value)

    JobProgressRecorder(job_id, session_factory=session_factory).record(
        JobStatus.ALERT, note="平台发布"
    )

    assert _status_of(session_factory, job_id) == JobStatus.PUBLISHED.value


def test_progress_leaves_a_claimed_job_to_its_publisher(session_factory) -> None:
    job_id = str(uuid.uuid4())
    _seed_job(
        session_factory,
        job_id,
        status=JobStatus.PUBLISHING.value,
        publish_claim_token="token-1",
    )

    JobProgressRecorder(job_id, session_factory=session_factory).record(
        JobStatus.FAILED, note="平台发布"
    )

    assert _status_of(session_factory, job_id) == JobStatus.PUBLISHING.value


def test_progress_drops_a_repeated_unlabelled_status(session_factory) -> None:
    """run_job's closing record duplicates the publish node's when nothing moved."""
    job_id = str(uuid.uuid4())
    _seed_job(session_factory, job_id)
    recorder = JobProgressRecorder(job_id, session_factory=session_factory)

    recorder.record(JobStatus.REVIEWING, note="初稿生成")
    recorder.record(JobStatus.REVIEWING)

    assert len(_events(session_factory, job_id)) == 1
