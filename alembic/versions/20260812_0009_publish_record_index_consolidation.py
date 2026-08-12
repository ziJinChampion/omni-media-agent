"""Collapse the two publish_records.job_id indexes into the one the model declares.

The baseline created a plain index on job_id and 20260804_0005 later added a
separate unique one, so every row maintained two indexes for the same column and
`alembic check` reported permanent drift against `unique=True, index=True`.

Revision ID: 20260812_0009
Revises: 20260812_0008
Create Date: 2026-08-12
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "20260812_0009"
down_revision = "20260812_0008"
branch_labels = None
depends_on = None

_TABLE = "publish_records"
_MODEL_INDEX = "ix_publish_records_job_id"
_LEGACY_UNIQUE_INDEX = "uq_publish_records_job_id"


def _indexes(bind) -> dict[str, dict]:
    return {index["name"]: index for index in sa.inspect(bind).get_indexes(_TABLE)}


def upgrade() -> None:
    indexes = _indexes(op.get_bind())
    model_index = indexes.get(_MODEL_INDEX)

    # Order matters: uniqueness must hold throughout. The plain index only goes
    # while the legacy unique one still enforces it, and that one only goes once
    # its replacement is in place.
    if model_index is not None and not model_index["unique"]:
        op.drop_index(_MODEL_INDEX, table_name=_TABLE)
        model_index = None
    if model_index is None:
        op.create_index(_MODEL_INDEX, _TABLE, ["job_id"], unique=True)
    if _LEGACY_UNIQUE_INDEX in indexes:
        op.drop_index(_LEGACY_UNIQUE_INDEX, table_name=_TABLE)


def downgrade() -> None:
    indexes = _indexes(op.get_bind())

    if _LEGACY_UNIQUE_INDEX not in indexes:
        op.create_index(_LEGACY_UNIQUE_INDEX, _TABLE, ["job_id"], unique=True)
    if _MODEL_INDEX in indexes:
        op.drop_index(_MODEL_INDEX, table_name=_TABLE)
    op.create_index(_MODEL_INDEX, _TABLE, ["job_id"], unique=False)
