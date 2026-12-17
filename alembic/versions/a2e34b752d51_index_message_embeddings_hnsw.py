"""Index HNSW des embeddings : la recherche de conversations similaires ne lit plus tous les vecteurs."""

from typing import Sequence, Union

from alembic import op

revision: str = "a2e34b752d51"
down_revision: Union[str, Sequence[str], None] = "e740afc706fa"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Why: hors transaction et CONCURRENTLY — une création ordinaire bloquerait l'écriture des embeddings le temps de
    # construire le graphe. Une construction interrompue laisse un index invalide : on le retire avant de recommencer.
    with op.get_context().autocommit_block():
        op.execute("DROP INDEX CONCURRENTLY IF EXISTS idx_conversation_message_embeddings_hnsw")
        op.create_index(
            "idx_conversation_message_embeddings_hnsw",
            "conversation_message_embeddings",
            ["embedding"],
            unique=False,
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
            postgresql_concurrently=True,
        )


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute("DROP INDEX CONCURRENTLY IF EXISTS idx_conversation_message_embeddings_hnsw")
