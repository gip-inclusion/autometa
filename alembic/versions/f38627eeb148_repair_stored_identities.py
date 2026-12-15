"""Adresses déjà stockées ramenées en minuscules, et demandes Slack dont le nom porte une parenthèse rendues à leur auteur."""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "f38627eeb148"
down_revision: Union[str, Sequence[str], None] = "a4c7e1b93f25"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Why: users.email et messages.author_email n'y sont pas, cette migration et la précédente les écrivent en minuscules.
STORED_ADDRESSES = [
    ("conversations", "user_id"),
    ("conversations", "flag_user_id"),
    ("conversations", "turn_user"),
    ("turns", "user_email"),
    ("reports", "user_id"),
    ("dashboards", "first_author_email"),
    ("dashboard_publications", "published_by"),
    ("uploaded_files", "user_id"),
    ("agents", "owner_email"),
    ("agent_proposals", "decided_by"),
    ("agent_deliveries", "approved_by"),
    ("user_favorites", "user_id"),
    ("conversation_message_embeddings", "user_id"),
    ("audit_criteria", "added_by"),
    ("audit_issues", "decided_by"),
    ("audit_sends", "recipient_email"),
    ("audit_sends", "sent_by"),
    ("audit_findings", "author_email"),
    ("audit_findings", "grouped_by"),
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

# Why: la reprise des auteurs s'arrêtait à la première parenthèse de la ligne, et laissait à la propriétaire la
# demande d'une personne dont le nom Slack en porte une (« Bob (PDI) (adresse) : ») ; la première adresse suivie
# de « : » est celle du demandeur, qui devient une personne connue.
ASKED_FROM_SLACK = r"""
    WITH asked AS (
        UPDATE messages m
        SET author_email = lower(substring(m.content from '(?:(?:^|\n\n---\n\n)[^\n]*?\(([^()\s]+@[^()\s]+)\) : ){1,1}?'))
        FROM conversations c
        WHERE c.id = m.conversation_id AND c.origin = 'slack' AND coalesce(m.type, m.role) = 'user'
          AND m.author_email IS DISTINCT FROM
              lower(substring(m.content from '(?:(?:^|\n\n---\n\n)[^\n]*?\(([^()\s]+@[^()\s]+)\) : ){1,1}?'))
          AND substring(m.content from '(?:(?:^|\n\n---\n\n)[^\n]*?\(([^()\s]+@[^()\s]+)\) : ){1,1}?') IS NOT NULL
        RETURNING m.author_email, m.timestamp
    )
    INSERT INTO users (email, first_seen_at, last_seen_at)
    SELECT author_email, min(timestamp), max(timestamp) FROM asked
    WHERE author_email LIKE '%@%.%'
    GROUP BY author_email
    ON CONFLICT (email) DO NOTHING
"""

# Why: la migration précédente a donné aux messages recopiés l'auteur que leur source avait alors, la propriétaire ;
# une copie ne garde pas l'origine Slack, elle reprend donc l'auteur que sa source a maintenant. Un message déjà
# attribué à l'un des auteurs possibles de sa source reste tel quel, sinon deux sources jumelles l'échangeraient
# sans fin.
COPIED = """
    UPDATE messages m SET author_email = o.author_email
    FROM conversations c, messages o
    WHERE c.id = m.conversation_id AND c.forked_from IS NOT NULL AND coalesce(m.type, m.role) = 'user'
      AND m.timestamp < c.created_at
      AND o.conversation_id = c.forked_from AND coalesce(o.type, o.role) = 'user'
      AND o.timestamp = m.timestamp AND o.content = m.content AND o.author_email IS NOT NULL
      AND NOT EXISTS (
          SELECT 1 FROM messages twin
          WHERE twin.conversation_id = c.forked_from AND coalesce(twin.type, twin.role) = 'user'
            AND twin.timestamp = m.timestamp AND twin.content = m.content
            AND twin.author_email IS NOT DISTINCT FROM m.author_email
      )
"""


def upgrade() -> None:
    op.execute(sa.text(ASKED_FROM_SLACK))
    # Why: une copie de copie attend que sa source soit corrigée ; chaque passe descend d'un niveau.
    while op.get_bind().execute(sa.text(COPIED)).rowcount:
        pass
    op.execute(sa.text(FAVORITES_ONCE))
    for table, column in STORED_ADDRESSES:
        stored = sa.table(table, sa.column(column)).c[column]
        op.execute(
            sa.update(stored.table).where(stored != sa.func.lower(stored)).values({column: sa.func.lower(stored)})
        )


def downgrade() -> None:
    """Rien à défaire : la graphie d'origine n'est pas gardée."""
