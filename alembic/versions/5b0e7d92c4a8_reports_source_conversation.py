"""Rattache chaque rapport sans origine à la conversation qui l'a enregistré."""

from typing import Sequence, Union

import sqlalchemy as sa

from alembic import op

revision: str = "5b0e7d92c4a8"
down_revision: Union[str, Sequence[str], None] = "695cbbcf08cb"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# Why: une copie garde la date de ses messages, donc un message antérieur à la copie est recopié : l'original l'emporte.
# MATERIALIZED : les messages, volumineux, ne sont parcourus qu'une fois.
SAVED_IN = r"""
    WITH saved AS MATERIALIZED (
        SELECT m.conversation_id, m.timestamp, found.id[1]::bigint AS report_id
        FROM messages m
        JOIN conversations c ON c.id = m.conversation_id
        CROSS JOIN LATERAL regexp_matches(m.content, 'Created report (\d{1,9})', 'g') AS found(id)
        WHERE m.type = 'tool_result' AND m.content LIKE '%Created report %'
          AND (c.forked_from IS NULL OR m.timestamp >= c.created_at)
    ), nearest AS (
        SELECT DISTINCT ON (r.id) r.id, s.conversation_id
        FROM reports r
        JOIN saved s ON s.report_id = r.id
            AND s.timestamp BETWEEN r.created_at - interval '10 minutes' AND r.created_at + interval '10 minutes'
        WHERE r.source_conversation_id IS NULL
        ORDER BY r.id, abs(extract(epoch FROM s.timestamp - r.created_at)), s.conversation_id
    )
    UPDATE reports r SET source_conversation_id = n.conversation_id
    FROM nearest n
    WHERE n.id = r.id
"""


def upgrade() -> None:
    op.execute(sa.text(SAVED_IN))


def downgrade() -> None:
    # Why: rien ne distingue un lien retrouvé d'un lien écrit à l'enregistrement ; tous restent justes.
    pass
