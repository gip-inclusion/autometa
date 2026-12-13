"""Table des tours : qui joue quoi, au nom de qui, et comment chaque tour finit."""

from typing import Sequence, Union

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "b1e8bef28f23"
down_revision: Union[str, Sequence[str], None] = "8d1f4c6a2e37"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "turns",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("conversation_id", sa.Text(), nullable=False),
        sa.Column("user_email", sa.Text(), nullable=True),
        sa.Column("question_id", sa.Integer(), nullable=True),
        sa.Column("prompt", sa.Text(), nullable=True),
        sa.Column("trace_headers", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("outcome", sa.Text(), nullable=True),
        sa.Column("worker", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["conversation_id"], ["conversations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("idx_turns_conversation", "turns", ["conversation_id", "id"], unique=False)
    op.create_index(
        "idx_turns_open_status", "turns", ["status", "id"], unique=False, postgresql_where=sa.text("status <> 'done'")
    )
    op.create_index(
        "uq_turns_open", "turns", ["conversation_id"], unique=True, postgresql_where=sa.text("status <> 'done'")
    )


def downgrade() -> None:
    op.drop_index("uq_turns_open", table_name="turns", postgresql_where=sa.text("status <> 'done'"))
    op.drop_index("idx_turns_open_status", table_name="turns", postgresql_where=sa.text("status <> 'done'"))
    op.drop_index("idx_turns_conversation", table_name="turns")
    op.drop_table("turns")
