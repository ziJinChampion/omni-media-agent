"""Alembic configuration helpers that keep normal SQLAlchemy URLs intact."""

from __future__ import annotations

from alembic.config import Config


def set_database_url(config: Config, database_url: str) -> None:
    """Set a URL through Alembic's ConfigParser interpolation boundary."""
    config.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))
