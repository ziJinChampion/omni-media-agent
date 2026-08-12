"""FastAPI TestClient tests (SPEC §4)."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete

from apps.api.main import app
from core.models.db import get_session
from core.models.entities import AccountRow
from core.models.schemas import JobStatus

ANIMAL_ACCOUNT = {
    "name": "animal-facts",
    "platform": "mock",
    "vertical": "animal",
    "keywords": ["奇特动物"],
    "cron": "0 9 * * *",
    "style_prompt": "小红书种草体",
    "human_review": False,
    "max_posts_per_day": 1,
}
GEO_ACCOUNT = {
    "name": "geo-facts",
    "platform": "mock",
    "vertical": "geography",
    "keywords": ["地理冷知识"],
    "cron": "30 9 * * *",
    "style_prompt": "抖音文案体",
    "human_review": True,
    "max_posts_per_day": 1,
}


@pytest.fixture()
def client():
    with TestClient(app) as c:  # triggers lifespan -> init_db()
        with get_session() as session:
            session.execute(delete(AccountRow))
            session.commit()
        for account in (ANIMAL_ACCOUNT, GEO_ACCOUNT):
            assert c.post("/accounts", json=account).status_code == 201
        yield c


def test_health(client: TestClient) -> None:
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


def test_development_cors_allows_only_the_local_console(client: TestClient) -> None:
    """Port 3000 can call port 8000, but arbitrary origins receive no CORS grant."""
    preflight = client.options(
        "/health",
        headers={
            "Origin": "http://localhost:3000",
            "Access-Control-Request-Method": "GET",
        },
    )
    untrusted = client.options(
        "/health",
        headers={
            "Origin": "https://evil.example",
            "Access-Control-Request-Method": "GET",
        },
    )

    assert preflight.status_code == 200
    assert preflight.headers["access-control-allow-origin"] == "http://localhost:3000"
    assert preflight.headers.get("access-control-allow-credentials") != "true"
    assert "access-control-allow-origin" not in untrusted.headers


def test_accounts_lists_only_stored_accounts(client: TestClient) -> None:
    """Listing config-file accounts would show accounts the operator never added."""
    resp = client.get("/accounts")
    assert resp.status_code == 200
    accounts = resp.json()
    assert [a["name"] for a in accounts] == ["animal-facts", "geo-facts"]

    client.delete("/accounts/animal-facts")
    client.delete("/accounts/geo-facts")

    assert client.get("/accounts").json() == []


def test_create_account_persists_the_full_config(client: TestClient) -> None:
    """A created account must come back with every scheduling field intact."""
    payload = {
        "name": "xhs-animal",
        "platform": "xhs",
        "vertical": "animal",
        "keywords": [" 深海生物 ", ""],
        "cron": "15 8 * * *",
        "style_prompt": "短句 + emoji",
        "human_review": True,
        "max_posts_per_day": 3,
        "language": "ja",
    }

    created = client.post("/accounts", json=payload)

    assert created.status_code == 201
    assert created.json() == {
        **payload,
        "keywords": ["深海生物"],
    }
    assert created.json() in client.get("/accounts").json()


def test_create_account_defaults_to_chinese_output(client: TestClient) -> None:
    """Accounts created before the language option must keep publishing Chinese."""
    payload = {**ANIMAL_ACCOUNT, "name": "no-language"}
    payload.pop("language", None)

    created = client.post("/accounts", json=payload)

    assert created.status_code == 201
    assert created.json()["language"] == "zh"


def test_create_account_rejects_a_duplicate_name(client: TestClient) -> None:
    """Two accounts with one name would make job attribution ambiguous."""
    resp = client.post("/accounts", json=ANIMAL_ACCOUNT)

    assert resp.status_code == 409
    assert len(client.get("/accounts").json()) == 2


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("cron", "not a cron"),
        ("cron", "0 9 * *"),
        ("name", "  "),
        ("name", "has space"),
        ("name", "a/b"),
        ("keywords", []),
        ("max_posts_per_day", 0),
    ],
)
def test_create_account_rejects_unusable_configuration(
    client: TestClient, field: str, value: object
) -> None:
    """An account the scheduler cannot run must not reach the database."""
    resp = client.post("/accounts", json={**ANIMAL_ACCOUNT, "name": "new", field: value})

    assert resp.status_code == 422
    assert len(client.get("/accounts").json()) == 2


def test_update_account_switches_the_post_language(client: TestClient) -> None:
    """Existing accounts must be able to change language without being recreated."""
    resp = client.patch("/accounts/animal-facts", json={"language": "en"})

    assert resp.status_code == 200
    assert resp.json()["language"] == "en"
    listed = {a["name"]: a for a in client.get("/accounts").json()}
    assert listed["animal-facts"]["language"] == "en"
    assert listed["geo-facts"]["language"] == "zh"


def test_update_account_rejects_an_unsupported_language(client: TestClient) -> None:
    assert client.patch("/accounts/animal-facts", json={"language": "kl"}).status_code == 422
    assert client.patch("/accounts/nope", json={"language": "en"}).status_code == 404


def test_delete_account_stops_scheduling_and_triggering(client: TestClient) -> None:
    """A deleted account must no longer be schedulable or triggerable."""
    resp = client.delete("/accounts/animal-facts")

    assert resp.status_code == 204
    assert "animal-facts" not in {a["name"] for a in client.get("/accounts").json()}
    assert client.post("/accounts/animal-facts/trigger").status_code == 404


def test_delete_unknown_account_404(client: TestClient) -> None:
    assert client.delete("/accounts/nope").status_code == 404


def test_trigger_and_get_job(client: TestClient) -> None:
    resp = client.post("/accounts/animal-facts/trigger")
    assert resp.status_code == 200
    job_id = resp.json()["job_id"]

    resp = client.get(f"/jobs/{job_id}")
    assert resp.status_code == 200
    body = resp.json()
    # status must be a legal JobStatus value
    assert JobStatus(body["status"]) in set(JobStatus)
    assert body["job_id"] == job_id
    assert body["account_name"] == "animal-facts"


def test_get_job_always_publishes_history_and_every_state_key(
    client: TestClient,
) -> None:
    """The console renders these fields unconditionally, so they must be present
    even for a job that failed before writing most of its state."""
    job_id = client.post("/accounts/animal-facts/trigger").json()["job_id"]

    body = client.get(f"/jobs/{job_id}").json()

    assert isinstance(body["history"], list)
    assert body["history"][0]["status"] == JobStatus.PENDING.value
    assert all(event["at"].endswith("+00:00") for event in body["history"])
    assert set(body["state"]) >= {
        "topic",
        "materials",
        "draft",
        "judge",
        "publish_result",
    }
    assert isinstance(body["state"]["materials"], list)


def test_job_timestamps_carry_an_explicit_utc_offset(client: TestClient) -> None:
    """Naive timestamps get read as local time by browsers."""
    client.post("/accounts/animal-facts/trigger")

    job = client.get("/jobs").json()[0]

    assert job["created_at"].endswith("+00:00")
    assert job["updated_at"].endswith("+00:00")


def test_trigger_unknown_account_404(client: TestClient) -> None:
    resp = client.post("/accounts/nope/trigger")
    assert resp.status_code == 404


def test_jobs_listing(client: TestClient) -> None:
    client.post("/accounts/animal-facts/trigger")
    resp = client.get("/jobs", params={"account": "animal-facts", "limit": 5})
    assert resp.status_code == 200
    jobs = resp.json()
    assert len(jobs) >= 1
    assert all(j["account_name"] == "animal-facts" for j in jobs)
    assert all(JobStatus(j["status"]) in set(JobStatus) for j in jobs)


def test_approve_reject_flow(client: TestClient) -> None:
    # geo-facts requires human review -> job should end up AWAITING_HUMAN.
    job_id = client.post("/accounts/geo-facts/trigger").json()["job_id"]
    job = client.get(f"/jobs/{job_id}").json()
    assert JobStatus(job["status"]) is JobStatus.AWAITING_HUMAN

    resp = client.post(f"/jobs/{job_id}/approve")
    assert resp.status_code == 200
    assert JobStatus(resp.json()["status"]) is JobStatus.PUBLISHED

    # second approve on a non-AWAITING_HUMAN job must conflict
    assert client.post(f"/jobs/{job_id}/approve").status_code == 409

    job_id2 = client.post("/accounts/geo-facts/trigger").json()["job_id"]
    resp = client.post(f"/jobs/{job_id2}/reject")
    assert resp.status_code == 200
    body = resp.json()
    assert JobStatus(body["status"]) is JobStatus.FAILED
    assert body["error"] == "rejected by human"

    assert client.post(f"/jobs/{job_id2}/reject").status_code == 409


def _failed_job_with_a_draft(client: TestClient) -> str:
    """geo-facts stops for review, so rejecting leaves a failed job that still
    holds the draft a retry can republish."""
    job_id = client.post("/accounts/geo-facts/trigger").json()["job_id"]
    assert client.post(f"/jobs/{job_id}/reject").status_code == 200
    return job_id


def test_retry_republishes_a_failed_job_from_its_existing_draft(
    client: TestClient,
) -> None:
    job_id = _failed_job_with_a_draft(client)

    resp = client.post(f"/jobs/{job_id}/retry")

    assert resp.status_code == 200
    body = resp.json()
    assert JobStatus(body["status"]) is JobStatus.PUBLISHED
    assert body["retry_count"] == 1
    assert body["error"] is None


def test_retry_refuses_a_job_that_already_published(client: TestClient) -> None:
    """Republishing a live post would duplicate it on the platform."""
    job_id = client.post("/accounts/geo-facts/trigger").json()["job_id"]
    assert client.post(f"/jobs/{job_id}/approve").status_code == 200

    resp = client.post(f"/jobs/{job_id}/retry")

    assert resp.status_code == 409
    assert "already been published" in resp.json()["detail"]


def test_retry_refuses_a_job_that_is_not_failed(client: TestClient) -> None:
    job_id = client.post("/accounts/geo-facts/trigger").json()["job_id"]

    resp = client.post(f"/jobs/{job_id}/retry")

    assert resp.status_code == 409
    assert JobStatus.AWAITING_HUMAN.value in resp.json()["detail"]


def test_retry_records_the_attempt_in_the_job_history(client: TestClient) -> None:
    job_id = _failed_job_with_a_draft(client)
    client.post(f"/jobs/{job_id}/retry")

    history = client.get(f"/jobs/{job_id}").json()["history"]

    notes = [event["note"] for event in history]
    assert "人工拒绝" in notes
    assert "人工重试发布（第 1 次）" in notes
    assert history[-1]["status"] == JobStatus.PUBLISHED.value


def test_retry_unknown_job_404(client: TestClient) -> None:
    assert client.post("/jobs/nope/retry").status_code == 404


def test_job_history_reports_the_stages_the_pipeline_actually_ran(
    client: TestClient,
) -> None:
    """The console used to render a fixed happy-path list; it must now show the
    transitions the backend recorded."""
    job_id = client.post("/accounts/animal-facts/trigger").json()["job_id"]

    history = client.get(f"/jobs/{job_id}").json()["history"]

    assert [event["status"] for event in history][0] == JobStatus.PENDING.value
    assert {"选题发现", "资料检索", "初稿生成", "AI 审稿"} <= {
        event["note"] for event in history
    }
    assert all(event["at"].endswith("+00:00") for event in history)
