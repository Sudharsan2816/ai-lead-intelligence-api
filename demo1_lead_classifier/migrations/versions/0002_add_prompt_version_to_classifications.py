"""add prompt_version to classifications

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-29 11:31:43.271572

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '0002'
down_revision: Union[str, Sequence[str], None] = '0001'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Add a required column to a table that already has rows.

    Autogenerate emits a single ADD COLUMN ... NOT NULL, which fails as soon as
    the table is not empty. Split it into add, backfill, constrain. Every row
    that predates this column was produced by the first prompt, hence 'v1'.
    """
    op.add_column(
        "classifications", sa.Column("prompt_version", sa.Text(), nullable=True)
    )
    op.execute(
        "UPDATE classifications SET prompt_version = 'v1' "
        "WHERE prompt_version IS NULL"
    )
    op.alter_column("classifications", "prompt_version", nullable=False)


def downgrade() -> None:
    op.drop_column("classifications", "prompt_version")
