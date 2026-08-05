"""Opt-in PostgreSQL migration coverage for the XHS publishing MVP."""

from __future__ import annotations

import os
import subprocess
import sys

import pytest
from sqlalchemy import create_engine, inspect, text


POSTGRES_TEST_URL = os.getenv("POSTGRES_TEST_URL")


@pytest.mark.skipif(not POSTGRES_TEST_URL, reason="set POSTGRES_TEST_URL")
def test_alembic_upgrade_creates_xhs_mvp_schema() -> None:
    """A fresh PostgreSQL upgrade provides the tables and constraints XHS needs."""
    env = {**os.environ, "DATABASE_URL": POSTGRES_TEST_URL}
    subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        env=env,
        check=True,
    )

    engine = create_engine(POSTGRES_TEST_URL)
    try:
        inspector = inspect(engine)
        assert {
            "accounts",
            "content_jobs",
            "publish_records",
            "account_credentials",
            "interactive_logins",
        } <= set(inspector.get_table_names())
        assert {"publish_claim_token", "publish_claimed_at"} <= {
            column["name"] for column in inspector.get_columns("content_jobs")
        }
        assert "uq_publish_records_job_id" in {
            index["name"] for index in inspector.get_indexes("publish_records")
        }
        assert "uq_interactive_logins_active_account" in {
            index["name"] for index in inspector.get_indexes("interactive_logins")
        }
        with engine.connect() as connection:
            assert connection.execute(text("SELECT version_num FROM alembic_version")).scalar_one() == "20260804_0006"
    finally:
        engine.dispose()
