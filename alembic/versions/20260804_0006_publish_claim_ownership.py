"""Persist ownership for an in-flight XHS publish claim.

Revision ID: 20260804_0006
Revises: 20260804_0005
Create Date: 2026-08-05
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "20260804_0006"
down_revision = "20260804_0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "content_jobs", sa.Column("publish_claim_token", sa.String(length=36), nullable=True)
    )
    op.add_column(
        "content_jobs", sa.Column("publish_claimed_at", sa.DateTime(), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("content_jobs", "publish_claimed_at")
    op.drop_column("content_jobs", "publish_claim_token")
