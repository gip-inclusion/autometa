"""Table users et auteur de chaque message d'utilisateur, avec la reprise de l'existant."""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "a4c7e1b93f25"
down_revision: Union[str, Sequence[str], None] = "8d1f4c6a2e37"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Why: une copie garde la date de ses messages ; ceux d'avant la copie sont les recopiés, écrits par l'auteur du
# message d'origine. Les autres sont de la propriétaire de la conversation.
WRITTEN_HERE = """
    UPDATE messages m SET author_email = lower(c.user_id)
    FROM conversations c
    WHERE c.id = m.conversation_id AND coalesce(m.type, m.role) = 'user'
      AND (c.forked_from IS NULL OR m.timestamp >= c.created_at)
"""

# Why: la demande Slack d'une autre personne que la propriétaire porte « Nom (adresse) : » en tête de son texte,
# après le bloc d'un fil joint en fichier quand il y en a un.
ASKED_FROM_SLACK = r"""
    UPDATE messages m
    SET author_email = lower(substring(m.content from '(?:^|\n\n---\n\n)[^\n(]*\(([^()\s]+@[^()\s]+)\) : '))
    FROM conversations c
    WHERE c.id = m.conversation_id AND c.origin = 'slack' AND coalesce(m.type, m.role) = 'user'
      AND substring(m.content from '(?:^|\n\n---\n\n)[^\n(]*\(([^()\s]+@[^()\s]+)\) : ') IS NOT NULL
"""

COPIED = """
    UPDATE messages m SET author_email = o.author_email
    FROM conversations c, messages o
    WHERE c.id = m.conversation_id AND c.forked_from IS NOT NULL AND coalesce(m.type, m.role) = 'user'
      AND m.timestamp < c.created_at AND m.author_email IS NULL
      AND o.conversation_id = c.forked_from AND coalesce(o.type, o.role) = 'user'
      AND o.timestamp = m.timestamp AND o.content = m.content AND o.author_email IS NOT NULL
"""

# Why: chaque colonne d'adresse avec la date de sa ligne, d'où sortent première et dernière visite ; une adresse
# sans domaine réel (« …@autometa », une partie locale seule) est une identité de système, pas une personne.
USERS = """
    INSERT INTO users (email, first_seen_at, last_seen_at)
    SELECT lower(email), min(at), max(at) FROM (
        SELECT user_id AS email, created_at AS at FROM conversations
        UNION ALL SELECT user_id, updated_at FROM conversations
        UNION ALL SELECT flag_user_id, coalesce(flagged_at, updated_at) FROM conversations
        UNION ALL SELECT turn_user, updated_at FROM conversations
        UNION ALL SELECT author_email, timestamp FROM messages
        UNION ALL SELECT user_id, created_at FROM reports
        UNION ALL SELECT first_author_email, created_at FROM dashboards
        UNION ALL SELECT published_by, published_at FROM dashboard_publications
        UNION ALL SELECT user_id, created_at FROM uploaded_files
        UNION ALL SELECT owner_email, created_at FROM agents
        UNION ALL SELECT decided_by, coalesce(decided_at, created_at) FROM agent_proposals
        UNION ALL SELECT approved_by, created_at FROM agent_deliveries
        UNION ALL SELECT user_id, created_at FROM user_favorites
        UNION ALL SELECT user_id, message_timestamp FROM conversation_message_embeddings
    ) seen
    WHERE email LIKE '%@%.%'
    GROUP BY lower(email)
"""


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("email", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=True),
        sa.Column("slack_id", sa.Text(), nullable=True),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("email"),
        sa.UniqueConstraint("slack_id"),
    )
    op.add_column("messages", sa.Column("author_email", sa.Text(), nullable=True))
    op.execute(sa.text(WRITTEN_HERE))
    op.execute(sa.text(ASKED_FROM_SLACK))
    # Why: une copie de copie attend que sa source soit remplie ; chaque passe descend d'un niveau.
    while op.get_bind().execute(sa.text(COPIED)).rowcount:
        pass
    op.execute(sa.text(USERS))


def downgrade() -> None:
    op.drop_column("messages", "author_email")
    op.drop_table("users")
