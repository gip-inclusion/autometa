"""Redis injoignable, le runner démarre, prend les tours et les joue jusqu'au bout : seuls les signaux se perdent."""

import asyncio
import socket

import pytest
from sqlalchemy import select

from tests.conftest import truncate_all_tables
from web.agents.fake import FakeBackend
from web.database import store
from web.db import get_db
from web.models import Turn
from web.runner import TaskRunner

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("_db")]


def turn_ends(conv_id: str) -> list[tuple[str, str | None]]:
    with get_db() as session:
        return [
            tuple(row) for row in session.execute(select(Turn.status, Turn.outcome).filter_by(conversation_id=conv_id))
        ]


@pytest.mark.parametrize("outage", ["refused", "silent"])
def test_a_turn_is_played_and_closed_while_redis_is_unreachable(mocker, outage):
    """Un Redis qui refuse la connexion ou qui l'accepte sans répondre : le tour finit quand même, clos dans la base."""
    truncate_all_tables()
    mocker.patch("web.runner.config.AGENT_FALLBACK_BACKEND", "")
    mocker.patch("web.runner.session_sync")
    mocker.patch("web.runner.get_agent", return_value=FakeBackend())
    conv_id = store.create_conversation(user_id="alice@example.com").id
    question = store.start_turn(conv_id, "bonjour")
    runner = TaskRunner()

    async def scenario():
        await runner.startup()
        submitted = await runner.submit(conv_id, question.id, question.content)
        async with asyncio.timeout(30):
            while store.get_conversation(conv_id, include_messages=False).needs_response:
                await asyncio.sleep(0.05)
        await runner.shutdown()
        return submitted

    with socket.create_server(("127.0.0.1", 0)) as server:
        mocker.patch("web.config.REDIS_URL", f"redis://127.0.0.1:{server.getsockname()[1]}/0")
        if outage == "refused":
            server.close()
        mocker.patch("web.redis_conn.SOCKET_TIMEOUT", 0.2)
        mocker.patch("web.redis_conn._pool", None)
        assert asyncio.run(scenario())

    assert turn_ends(conv_id) == [("done", "clean")]
    assert [(m.type, m.content) for m in store.get_conversation(conv_id).messages] == [
        ("user", "bonjour"),
        ("assistant", "Réponse factice : bonjour"),
    ]
