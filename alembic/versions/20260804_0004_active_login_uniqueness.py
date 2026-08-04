"""Enforce one active interactive login per account.

Revision ID: 20260804_0004
Revises: 20260804_0003
Create Date: 2026-08-04
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "20260804_0004"
down_revision = "20260804_0003"
branch_labels = None
depends_on = None


_ACTIVE_LOGIN_PREDICATE = sa.text("status IN ('pending', 'waiting_for_user')")


def upgrade() -> None:
    op.create_index(
        "uq_interactive_logins_active_account",
        "interactive_logins",
        ["account_name"],
        unique=True,
        sqlite_where=_ACTIVE_LOGIN_PREDICATE,
        postgresql_where=_ACTIVE_LOGIN_PREDICATE,
    )


def downgrade() -> None:
    op.drop_index(
        "uq_interactive_logins_active_account", table_name="interactive_logins"
    )
