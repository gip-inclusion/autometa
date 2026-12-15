"""Membres d'une conversation : qui y a été ajouté, ou y a écrit ; reprise des auteurs des conversations ouvertes."""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "c5e9a2d74f18"
down_revision: Union[str, Sequence[str], None] = "d4f1a8c36b27"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Why: qui écrit dans une conversation en devient membre ; dans celles qui sont ouvertes aujourd'hui, les autres
# personnes qui y ont déjà écrit le sont donc, depuis leur premier message. Les messages recopiés par une
# duplication, datés d'avant elle, ne comptent pas : leurs auteurs n'ont rien écrit dans la copie.
WROTE_IN_AN_OPEN_ONE = """
    INSERT INTO conversation_members (conversation_id, email, added_by, added_at)
    SELECT m.conversation_id, m.author_email, m.author_email, min(m.timestamp)
    FROM messages m JOIN conversations c ON c.id = m.conversation_id
    WHERE c.access = 'open' AND m.author_email IS NOT NULL
      AND m.author_email <> lower(coalesce(c.user_id, ''))
      AND (c.forked_from IS NULL OR m.timestamp >= c.created_at)
    GROUP BY m.conversation_id, m.author_email
"""


def upgrade() -> None:
    op.create_table(
        "conversation_members",
        sa.Column("conversation_id", sa.Text(), nullable=False),
        sa.Column("email", sa.Text(), nullable=False),
        sa.Column("added_by", sa.Text(), nullable=False),
        sa.Column("added_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["conversation_id"], ["conversations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("conversation_id", "email"),
    )
    op.create_index("idx_conversation_members_email", "conversation_members", ["email"])
    op.execute(sa.text(WROTE_IN_AN_OPEN_ONE))


def downgrade() -> None:
    op.drop_index("idx_conversation_members_email", table_name="conversation_members")
    op.drop_table("conversation_members")
