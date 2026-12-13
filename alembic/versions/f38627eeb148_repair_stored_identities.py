"""Adresses déjà stockées ramenées en minuscules, comme celles qui entrent désormais."""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "f38627eeb148"
down_revision: Union[str, Sequence[str], None] = "a4c7e1b93f25"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Why: users.email et messages.author_email n'y sont pas, la migration précédente les écrit en minuscules ; relire
# messages allongerait le verrou qu'elle tient sur la table.
STORED_ADDRESSES = [
    ("conversations", "user_id"),
    ("conversations", "flag_user_id"),
    ("conversations", "turn_user"),
    ("reports", "user_id"),
    ("dashboards", "first_author_email"),
    ("dashboard_publications", "published_by"),
    ("uploaded_files", "user_id"),
    ("agents", "owner_email"),
    ("agent_proposals", "decided_by"),
    ("agent_deliveries", "approved_by"),
    ("user_favorites", "user_id"),
    ("conversation_message_embeddings", "user_id"),
]

# Why: un favori posé sur le même objet sous plusieurs graphies d'une adresse heurterait l'unicité une fois en
# minuscules ; il n'en reste qu'un, celui déjà en minuscules s'il existe.
FAVORITES_ONCE = """
    DELETE FROM user_favorites WHERE id IN (
        SELECT id FROM (
            SELECT id, row_number() OVER (
                PARTITION BY lower(user_id), item_type, item_id ORDER BY user_id <> lower(user_id), id
            ) AS rank
            FROM user_favorites
        ) ranked
        WHERE rank > 1
    )
"""


def upgrade() -> None:
    op.execute(sa.text(FAVORITES_ONCE))
    for table, column in STORED_ADDRESSES:
        stored = sa.table(table, sa.column(column)).c[column]
        op.execute(
            sa.update(stored.table).where(stored != sa.func.lower(stored)).values({column: sa.func.lower(stored)})
        )


def downgrade() -> None:
    """Rien à défaire : la graphie d'origine n'est pas gardée."""
