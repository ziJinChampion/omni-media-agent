"""Allow credentials without a typed login identifier.

A QR-code login produces a browser session before the operator ever supplies a
phone number or email, so the identifier column becomes nullable.

Revision ID: 20260811_0007
Revises: 20260804_0006
Create Date: 2026-08-11
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "20260811_0007"
down_revision = "20260804_0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("account_credentials") as batch_op:
        batch_op.alter_column(
            "login_identifier_encrypted", existing_type=sa.Text(), nullable=True
        )


def downgrade() -> None:
    op.execute(
        "UPDATE account_credentials SET login_identifier_encrypted = '' "
        "WHERE login_identifier_encrypted IS NULL"
    )
    with op.batch_alter_table("account_credentials") as batch_op:
        batch_op.alter_column(
            "login_identifier_encrypted", existing_type=sa.Text(), nullable=False
        )
