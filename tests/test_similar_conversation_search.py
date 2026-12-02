"""Recommendations use the closest indexed message of each conversation."""

import math

import pytest

from web import config
from web.database import store
from web.db import get_db
from web.helpers import utcnow
from web.models import ConversationMessageEmbedding

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("_db")]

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


def embed_message(conv, content, vector, role="user"):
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
                embedding_model=config.EMBEDDING_MODEL,
                embedding=vector,
            )
        )


def test_similar_groups_by_best_message_and_limits_to_three(client, mocker):
    current = store.create_conversation(user_id=ALICE)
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
