"""Réglage d'accès de chaque conversation : lecture pour tous, sauf celles de Slack encore ouvertes à leur fil."""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "b8d2f6a41c39"
down_revision: Union[str, Sequence[str], None] = "f38627eeb148"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("conversations", sa.Column("access", sa.Text(), nullable=False, server_default="shared"))
    op.create_check_constraint("ck_conversations_access", "conversations", "access IN ('restricted', 'shared', 'open')")
    # Why: tant que sa propriétaire n'y a pas écrit depuis le site, une conversation venue de Slack prend les
    # demandes de toute personne admise : c'est « ouverte ». Verrouillée, seule sa propriétaire y écrit.
    op.execute(sa.text("UPDATE conversations SET access = 'open' WHERE origin = 'slack' AND NOT slack_locked"))


def downgrade() -> None:
    op.drop_constraint("ck_conversations_access", "conversations", type_="check")
    op.drop_column("conversations", "access")
