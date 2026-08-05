"""Enforce one publish record for each content job.

Revision ID: 20260804_0005
Revises: 20260804_0004
Create Date: 2026-08-05
"""

from __future__ import annotations

from alembic import op


revision = "20260804_0005"
down_revision = "20260804_0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "uq_publish_records_job_id", "publish_records", ["job_id"], unique=True
    )


def downgrade() -> None:
    op.drop_index("uq_publish_records_job_id", table_name="publish_records")
