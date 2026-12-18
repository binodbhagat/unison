"""add canned_replies table

Revision ID: 0002_canned_replies
Revises: 5ec70c43aea9
Create Date: 2026-12-18 22:10:00
"""
from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa

revision: str = "0002_canned_replies"
down_revision: Union[str, None] = "5ec70c43aea9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "canned_replies",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("workspace_id", sa.String(length=36), nullable=False),
        sa.Column("shortcode", sa.String(length=64), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("workspace_id", "shortcode", name="uq_canned_workspace_shortcode"),
    )
    op.create_index(op.f("ix_canned_replies_workspace_id"), "canned_replies", ["workspace_id"], unique=False)


def downgrade() -> None:
    op.drop_index(op.f("ix_canned_replies_workspace_id"), table_name="canned_replies")
    op.drop_table("canned_replies")
