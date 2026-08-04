"""Add encrypted account credentials and XHS session state.

Revision ID: 20260804_0002
Revises: 20260804_0001
Create Date: 2026-08-04
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = "20260804_0002"
down_revision = "20260804_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "account_credentials",
        sa.Column("account_name", sa.String(length=128), nullable=False),
        sa.Column("platform", sa.String(length=32), nullable=False),
        sa.Column("login_identifier_encrypted", sa.Text(), nullable=False),
        sa.Column("password_encrypted", sa.Text(), nullable=True),
        sa.Column("storage_state_encrypted", sa.Text(), nullable=True),
        sa.Column("session_status", sa.String(length=32), nullable=False),
        sa.Column("session_updated_at", sa.DateTime(), nullable=True),
        sa.Column("last_login_error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("account_name"),
    )


def downgrade() -> None:
    op.drop_table("account_credentials")
