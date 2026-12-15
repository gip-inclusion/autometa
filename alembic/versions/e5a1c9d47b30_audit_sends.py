"""audit sends : what an admin sent to the author of a conversation, and which findings it told."""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "e5a1c9d47b30"
down_revision: Union[str, Sequence[str], None] = "d9b3f6a82c17"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "audit_sends",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("conversation_id", sa.Text(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("recipient_email", sa.Text(), nullable=True),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("slack_channel", sa.Text(), nullable=True),
        sa.Column("slack_ts", sa.Text(), nullable=True),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("sent_by", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.add_column("audit_findings", sa.Column("send_id", sa.Integer(), nullable=True))
    op.create_foreign_key(
        "audit_findings_send_id_fkey", "audit_findings", "audit_sends", ["send_id"], ["id"], ondelete="SET NULL"
    )


def downgrade() -> None:
    op.drop_constraint("audit_findings_send_id_fkey", "audit_findings", type_="foreignkey")
    op.drop_column("audit_findings", "send_id")
    op.drop_table("audit_sends")
