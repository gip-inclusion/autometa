"""Le runner reprend : tours joués malgré Redis injoignable, conversations laissées en cours par l'ancien code."""

import asyncio
import socket
import threading
from datetime import timedelta

import fakeredis.aioredis
import pytest
from sqlalchemy import select, update

from tests.conftest import truncate_all_tables
from web.agents.fake import FakeBackend
from web.database import store
from web.db import get_db
from web.helpers import utcnow
from web.models import Conversation, Turn
from web.runner import Running, TaskRunner

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("_db")]


def turn_ends(conv_id: str) -> list[tuple[str, str | None]]:
    with get_db() as session:
        return [
            tuple(row) for row in session.execute(select(Turn.status, Turn.outcome).filter_by(conversation_id=conv_id))
        ]


def test_a_conversation_the_old_code_left_running_is_released_within_a_minute_of_the_deploy(mocker):
    """L'ancien code n'écrivait pas de ligne `turns` : une conversation qu'il a laissée en cours est rendue vite."""
    truncate_all_tables()
    mocker.patch("web.runner.get_redis", return_value=fakeredis.aioredis.FakeRedis(decode_responses=True))
    conv_id = store.create_conversation(user_id="alice@example.com").id
    store.add_message(conv_id, "user", "q0")
    store.update_conversation(conv_id, needs_response=True)
    with get_db() as session:
        session.execute(
            update(Conversation).where(Conversation.id == conv_id).values(updated_at=utcnow() - timedelta(seconds=31))
        )
    runner = TaskRunner()

    async def scenario():
        sweep = asyncio.create_task(runner._sweep_loop())
        async with asyncio.timeout(5):
            while store.get_conversation(conv_id, include_messages=False).needs_response:
                await asyncio.sleep(0.05)
        sweep.cancel()
        await asyncio.gather(sweep, return_exceptions=True)

    asyncio.run(scenario())

    assert [(m.type, m.content) for m in store.get_conversation(conv_id).messages] == [
        ("user", "q0"),
        ("assistant", "\n\n*Interrompu (tâche bloquée).*\n\n"),
    ]


@pytest.mark.parametrize("outage", ["refused", "silent"])
def test_a_turn_is_played_and_closed_while_redis_is_unreachable(mocker, outage):
    """Un Redis qui refuse la connexion ou qui l'accepte sans répondre : le tour finit quand même, clos dans la base."""
    truncate_all_tables()
    mocker.patch("web.runner.config.AGENT_FALLBACK_BACKEND", "")
    mocker.patch("web.runner.session_sync").get_session_path.return_value.exists.return_value = False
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


def test_a_turn_taken_while_the_process_shuts_down_is_left_ready_for_the_next_one(mocker):
    """L'arrêt annule la boucle pendant que sa prise est dans son thread : le tour pris n'est joué par personne ici."""
    truncate_all_tables()
    mocker.patch("web.runner.get_redis", return_value=fakeredis.aioredis.FakeRedis(decode_responses=True))
    mocker.patch("web.runner.get_agent", return_value=FakeBackend())
    conv_id = store.create_conversation(user_id="alice@example.com").id
    question = store.start_turn(conv_id, "q0")
    store.submit_turn(conv_id, question.id, "q0")
    taking, taken = threading.Event(), threading.Event()
    take_turn = store.take_turn

    def slow_take(worker, busy=None):
        taking.set()
        taken.wait(10)
        return take_turn(worker, busy)

    mocker.patch.object(store, "take_turn", side_effect=slow_take)
    runner = TaskRunner()

    async def scenario():
        await runner.startup()
        await asyncio.to_thread(taking.wait, 10)
        asyncio.get_running_loop().call_later(0.3, taken.set)
        await runner.shutdown()
        await asyncio.sleep(0.5)

    asyncio.run(scenario())

    assert turn_ends(conv_id) == [("pending", None)]


def test_the_sweep_of_a_conversation_of_the_old_code_leaves_alone_a_turn_opened_since_it_looked(mocker):
    truncate_all_tables()
    mocker.patch("web.runner.get_redis", return_value=fakeredis.aioredis.FakeRedis(decode_responses=True))
    conv_id = store.create_conversation(user_id="alice@example.com").id
    store.add_message(conv_id, "user", "q0")
    store.update_conversation(conv_id, needs_response=True)
    with get_db() as session:
        session.execute(
            update(Conversation).where(Conversation.id == conv_id).values(updated_at=utcnow() - timedelta(seconds=31))
        )
    first, second = TaskRunner(), TaskRunner()

    async def scenario():
        seen = await asyncio.to_thread(store.lost_turns, [], 30, 60, 30)
        await first._release(*seen[0])
        fresh = store.start_turn(conv_id, "q1")
        await second.submit(conv_id, fresh.id, "q1")
        await second._release(*seen[0])

    asyncio.run(scenario())

    assert turn_ends(conv_id) == [("pending", None)]


def test_a_turn_registered_but_not_yet_started_when_the_process_shuts_down_is_left_ready(mocker):
    """L'arrêt annule la tâche du tour avant son premier pas : son `finally` ne tourne pas."""
    truncate_all_tables()
    mocker.patch("web.runner.get_redis", return_value=fakeredis.aioredis.FakeRedis(decode_responses=True))
    mocker.patch("web.runner.get_agent", return_value=FakeBackend())
    conv_id = store.create_conversation(user_id="alice@example.com").id
    question = store.start_turn(conv_id, "q0")
    store.submit_turn(conv_id, question.id, "q0")
    runner = TaskRunner()

    async def scenario():
        running = Running(await asyncio.to_thread(store.take_turn, runner._worker_id, []))
        runner._running[running.turn.id] = running
        running.task = asyncio.create_task(runner._run_turn(running))
        await runner.shutdown()

    asyncio.run(scenario())

    assert turn_ends(conv_id) == [("pending", None)]
