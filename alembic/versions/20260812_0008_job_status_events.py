"""Append-only log of job status transitions.

The console previously synthesised a job's history from created_at/updated_at
because only the latest status was stored. This table records every transition
so the pipeline stages an operator sees are the ones that actually happened.

Revision ID: 20260812_0008
Revises: 20260811_0007
Create Date: 2026-08-12
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "20260812_0008"
down_revision = "20260811_0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # init_db() runs create_all on startup, so anyone who booted the API before
    # migrating already has this table. Creating it again aborts the whole
    # upgrade — and on Postgres that rolls back the pending migrations behind it
    # too, leaving the schema further behind than it started.
    if sa.inspect(op.get_bind()).has_table("job_status_events"):
        return

    op.create_table(
        "job_status_events",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("job_id", sa.String(length=36), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["job_id"], ["content_jobs.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_job_status_events_job_id", "job_status_events", ["job_id"], unique=False
    )


def downgrade() -> None:
    if not sa.inspect(op.get_bind()).has_table("job_status_events"):
        return
    op.drop_index("ix_job_status_events_job_id", table_name="job_status_events")
    op.drop_table("job_status_events")
