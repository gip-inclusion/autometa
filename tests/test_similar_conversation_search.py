"""Recommendations use the closest indexed message of each conversation."""

import math

import pytest
from sqlalchemy import event, text, true

from web import config
from web.database import store
from web.db import get_db, get_engine
from web.helpers import utcnow
from web.models import ConversationMessageEmbedding

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("app")]

ALICE = "alice@example.com"
BOB = "bob@example.com"


@pytest.fixture(autouse=True)
def embedding_model_ready(mocker):
    mocker.patch("web.routes.conversations.is_embedding_model_ready", return_value=True)


def headers(email=ALICE):
    return {"X-Forwarded-Email": email}


def unit_vector(axis):
    values = [0.0] * 256
    values[axis] = 1.0
    return values


def embedded_conversation(content, axis, title=None, user_id=ALICE):
    conv = store.create_conversation(user_id=user_id)
    if title:
        store.update_conversation(conv.id, title=title)
    embed_message(conv, content, unit_vector(axis))
    return conv


def embed_message(conv, content, vector, role="user", embedding_model=config.EMBEDDING_MODEL):
    message = store.add_message(conv.id, role, content)
    with get_db() as session:
        session.add(
            ConversationMessageEmbedding(
                message_id=message.id,
                conversation_id=conv.id,
                user_id=conv.user_id,
                role=role,
                content_hash=f"hash-{message.id}",
                content_length=len(content),
                message_timestamp=utcnow(),
                embedding_model=embedding_model,
                embedding=vector,
            )
        )


@pytest.mark.parametrize("current_indexed", [False, True])
def test_similar_groups_by_best_message_and_limits_to_three(client, mocker, current_indexed):
    current = store.create_conversation(user_id=ALICE)
    if current_indexed:
        embed_message(current, "Question actuelle", unit_vector(0))
    else:
        store.add_message(current.id, "user", "Question actuelle")
    closest = embedded_conversation("Question éloignée", axis=1, title="Fréquentation", user_id=BOB)
    embed_message(closest, "Réponse sur les visites du portail.", unit_vector(0), role="assistant")

    ranked = []
    for cosine in (0.8, 0.6, 0.4):
        conv = store.create_conversation(user_id=BOB)
        vector = [cosine, math.sqrt(1 - cosine**2)] + [0.0] * 254
        embed_message(conv, "Analyse des visites", vector, role="report")
        ranked.append(conv.id)

    embed = mocker.patch("web.routes.conversations.embed_query", return_value=unit_vector(0))
    response = client.get(f"/api/conversations/{current.id}/similar", headers=headers())

    assert response.status_code == 200
    results = response.json()["conversations"]
    assert [conv["id"] for conv in results] == [closest.id, *ranked[:2]]
    assert results[0] == {"id": closest.id, "title": "Fréquentation"}
    embed.assert_called_once_with("Question actuelle")


def test_embedding_search_includes_conversations_from_different_users():
    alice = embedded_conversation("Question Alice", axis=0, user_id=ALICE)
    bob = embedded_conversation("Question Bob", axis=1, user_id=BOB)

    results = store.search_conversation_ids_by_embedding(unit_vector(0), 1.0, "excluded", limit=3, readable=true())

    assert results == [alice.id, bob.id]


@pytest.mark.parametrize("max_distance, included", [(0.99, False), (1.0, True), (1.01, True)])
def test_embedding_search_distance_threshold_is_inclusive(max_distance, included):
    conv = embedded_conversation("Question orthogonale", axis=1)

    results = store.search_conversation_ids_by_embedding(
        unit_vector(0), max_distance, "excluded", limit=3, readable=true()
    )

    assert results == ([conv.id] if included else [])


@pytest.mark.parametrize(
    "conv_type, embedding_model",
    [
        pytest.param("report", config.EMBEDDING_MODEL, id="non-exploration"),
        pytest.param("exploration", "other-model", id="different-model"),
    ],
)
def test_embedding_search_excludes_wrong_type_or_model(conv_type, embedding_model):
    conv = store.create_conversation(user_id=ALICE, conv_type=conv_type)
    embed_message(conv, "Question identique", unit_vector(0), embedding_model=embedding_model)

    results = store.search_conversation_ids_by_embedding(unit_vector(0), 0.75, "excluded", limit=3, readable=true())

    assert results == []


def test_embedding_search_reads_the_hnsw_index_instead_of_every_vector():
    executed = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        executed.append((statement, parameters))

    event.listen(get_engine(), "before_cursor_execute", capture)
    try:
        store.search_conversation_ids_by_embedding(unit_vector(0), 1.0, "none", 3, true())
    finally:
        event.remove(get_engine(), "before_cursor_execute", capture)
    statement, parameters = executed[-1]

    index = next(
        i
        for i in ConversationMessageEmbedding.__table__.indexes
        if i.name == "idx_conversation_message_embeddings_hnsw"
    )
    with get_db() as session:
        # Why: `create_all` n'ajoute pas un index à une table déjà créée par une version antérieure.
        index.create(session.connection(), checkfirst=True)
        # Why: sur une table de test presque vide le planificateur préfère la lecture complète ;
        # l'écarter, avec l'index du nom de modèle et son tri, montre si l'index HNSW est utilisable, pas s'il est rentable.
        session.execute(text("SET LOCAL enable_seqscan = off"))
        session.execute(text("SET LOCAL enable_bitmapscan = off"))
        session.execute(text("SET LOCAL enable_sort = off"))
        plan = session.connection().exec_driver_sql(f"EXPLAIN {statement}", parameters).scalars().all()

    assert "idx_conversation_message_embeddings_hnsw" in "\n".join(plan)


def test_embedding_search_asks_the_index_for_as_many_neighbours_as_it_groups():
    executed = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        executed.append((statement, parameters))

    event.listen(get_engine(), "before_cursor_execute", capture)
    try:
        store.search_conversation_ids_by_embedding(unit_vector(0), 1.0, "none", 3, true())
    finally:
        event.remove(get_engine(), "before_cursor_execute", capture)

    assert any("hnsw.ef_search" in statement and "200" in str(parameters) for statement, parameters in executed)


def test_a_long_conversation_near_the_query_does_not_crowd_out_the_others():
    current = store.create_conversation(user_id=ALICE)
    for n in range(250):
        embed_message(current, f"message {n}", unit_vector(0))
    near = [0.99, math.sqrt(1 - 0.99**2), *[0.0] * 254]
    others = [store.create_conversation(user_id=ALICE) for _ in range(3)]
    for conv in others:
        embed_message(conv, "autre", near)

    found = store.search_conversation_ids_by_embedding(unit_vector(0), 0.5, current.id, 3, true())

    assert sorted(found) == sorted(conv.id for conv in others)
