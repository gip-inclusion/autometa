"""La recherche des conversations passe à l'index plein texte français, à la place de l'index trigramme."""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "695cbbcf08cb"
down_revision: Union[str, Sequence[str], None] = "e740afc706fa"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

SEARCHED = sa.text("type IN ('user', 'assistant', 'slack_context')")


def upgrade() -> None:
    # Why: hors transaction et CONCURRENTLY — une création ordinaire bloquerait l'écriture des messages, donc tous les
    # tours en cours. Le nouvel index est prêt avant que l'ancien soit retiré : la recherche en garde un tout du long.
    with op.get_context().autocommit_block():
        op.execute("DROP INDEX CONCURRENTLY IF EXISTS idx_messages_fts")
        op.create_index(
            "idx_messages_fts",
            "messages",
            [
                sa.text(
                    r"to_tsvector('french'::regconfig, CASE WHEN type = 'slack_context' THEN regexp_re"
                    r"place(left(content, 100000), '\\[nrt]', ' ', 'g') ELSE left(content, 100000) END)"
                )
            ],
            unique=False,
            postgresql_using="gin",
            postgresql_where=SEARCHED,
            postgresql_concurrently=True,
        )
        op.execute("DROP INDEX CONCURRENTLY IF EXISTS idx_messages_search")


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute("DROP INDEX CONCURRENTLY IF EXISTS idx_messages_search")
        op.create_index(
            "idx_messages_search",
            "messages",
            ["content"],
            unique=False,
            postgresql_using="gin",
            postgresql_ops={"content": "gin_trgm_ops"},
            postgresql_where=SEARCHED,
            postgresql_concurrently=True,
        )
        op.execute("DROP INDEX CONCURRENTLY IF EXISTS idx_messages_fts")
