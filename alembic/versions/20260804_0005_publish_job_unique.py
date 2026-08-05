"""Enforce one publish record for each content job.

Revision ID: 20260804_0005
Revises: 20260804_0004
Create Date: 2026-08-05
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "20260804_0005"
down_revision = "20260804_0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    _raise_if_duplicate_job_ids(op.get_bind())
    op.create_index(
        "uq_publish_records_job_id", "publish_records", ["job_id"], unique=True
    )


def downgrade() -> None:
    op.drop_index("uq_publish_records_job_id", table_name="publish_records")


def _raise_if_duplicate_job_ids(connection: sa.Connection) -> None:
    duplicates = connection.execute(
        sa.text(
            "SELECT job_id FROM publish_records "
            "GROUP BY job_id HAVING COUNT(*) > 1 LIMIT 5"
        )
    ).scalars().all()
    if duplicates:
        raise RuntimeError(
            "Cannot create the publish-record uniqueness constraint: duplicate "
            "publish records exist. Resolve duplicate job IDs before retrying the migration."
        )
