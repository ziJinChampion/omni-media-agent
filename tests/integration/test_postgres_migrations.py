"""Opt-in PostgreSQL migration coverage for the XHS publishing MVP."""

from __future__ import annotations

import os
import re
import subprocess
import sys
import uuid
from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.schema import CreateSchema, DropSchema

from core.alembic_config import set_database_url


POSTGRES_TEST_URL = os.getenv("POSTGRES_TEST_URL")
ROOT = Path(__file__).resolve().parents[2]


def test_require_test_database_rejects_production_database() -> None:
    """A non-test URL cannot be used for migration integration coverage."""
    with pytest.raises(ValueError, match="database name ending in '_test'"):
        _require_test_database("postgresql+psycopg://omni:omni_local@localhost/omni_media")


def test_database_url_with_schema_sets_only_search_path() -> None:
    """Alembic receives the generated schema through PostgreSQL connection options."""
    schema_name = "omni_test_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    configured_url = _database_url_with_schema(
        "postgresql+psycopg://omni:omni_local@localhost/omni_media_test"
        "?sslmode=disable&options=-csearch_path%3Dpublic",
        schema_name,
    )

    assert "%%" not in configured_url
    config = Config(str(ROOT / "alembic.ini"))
    set_database_url(config, configured_url)
    parsed_url = make_url(config.get_main_option("sqlalchemy.url"))
    assert parsed_url.database == "omni_media_test"
    assert parsed_url.password == "omni_local"
    assert parsed_url.query == {
        "options": f"-csearch_path={schema_name}",
        "sslmode": "disable",
    }


def _require_test_database(database_url: str) -> None:
    parsed_url = make_url(database_url)
    if (
        not parsed_url.drivername.startswith("postgresql")
        or not parsed_url.database
        or not parsed_url.database.endswith("_test")
    ):
        raise ValueError(
            "POSTGRES_TEST_URL must be PostgreSQL and use a database name ending in '_test'"
        )


def _require_random_test_schema(schema_name: str) -> None:
    if re.fullmatch(r"omni_test_[0-9a-f]{32}", schema_name) is None:
        raise ValueError("refusing to operate on a non-random test schema")


def _new_schema_name() -> str:
    return f"omni_test_{uuid.uuid4().hex}"


def _database_url_with_schema(database_url: str, schema_name: str) -> str:
    _require_test_database(database_url)
    _require_random_test_schema(schema_name)
    configured_url = make_url(database_url).update_query_dict(
        {"options": f"-csearch_path={schema_name}"}
    )
    return configured_url.render_as_string(hide_password=False)


@pytest.mark.skipif(not POSTGRES_TEST_URL, reason="set POSTGRES_TEST_URL")
def test_alembic_upgrade_creates_xhs_mvp_schema() -> None:
    """A fresh PostgreSQL upgrade provides the tables and constraints XHS needs."""
    _require_test_database(POSTGRES_TEST_URL)
    schema_name = _new_schema_name()
    engine = create_engine(POSTGRES_TEST_URL)
    schema_created = False
    try:
        with engine.begin() as connection:
            connection.execute(CreateSchema(schema_name))
            schema_created = True
            assert inspect(connection).get_table_names(schema=schema_name) == []

        env = {
            **os.environ,
            "DATABASE_URL": _database_url_with_schema(
                POSTGRES_TEST_URL, schema_name
            ),
        }
        subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            env=env,
            check=True,
        )

        inspector = inspect(engine)
        assert {
            "accounts",
            "content_jobs",
            "publish_records",
            "account_credentials",
            "interactive_logins",
            "job_status_events",
        } <= set(inspector.get_table_names(schema=schema_name))
        assert {"publish_claim_token", "publish_claimed_at"} <= {
            column["name"]
            for column in inspector.get_columns("content_jobs", schema=schema_name)
        }
        # One publish record per job is the invariant; which index carries it has
        # changed once already, so assert the guarantee rather than a name.
        publish_indexes = inspector.get_indexes("publish_records", schema=schema_name)
        assert [
            index["name"]
            for index in publish_indexes
            if index["unique"] and index["column_names"] == ["job_id"]
        ] == ["ix_publish_records_job_id"]
        assert [
            index["name"]
            for index in publish_indexes
            if index["column_names"] == ["job_id"]
        ] == ["ix_publish_records_job_id"]
        assert "uq_interactive_logins_active_account" in {
            index["name"]
            for index in inspector.get_indexes(
                "interactive_logins", schema=schema_name
            )
        }
        assert {
            column["name"]: column["nullable"]
            for column in inspector.get_columns(
                "account_credentials", schema=schema_name
            )
        }["login_identifier_encrypted"] is True
        with engine.connect() as connection:
            head = connection.execute(
                text(
                    f'SELECT version_num FROM "{schema_name}".alembic_version'
                )
            ).scalar_one()
            assert head == "20260812_0009"
    finally:
        try:
            if schema_created:
                _require_random_test_schema(schema_name)
                with engine.begin() as connection:
                    connection.execute(DropSchema(schema_name, cascade=True))
        finally:
            engine.dispose()
