"""Arrêter reçu par un autre processus que celui qui joue le tour : la base le clôt, le battement l'arrête."""

import asyncio

import fakeredis.aioredis
import pytest
from sqlalchemy import select

from tests.conftest import truncate_all_tables
from web.agents.base import AgentMessage
from web.agents.fake import FakeBackend
from web.database import store
from web.db import get_db
from web.models import Turn
from web.runner import TaskRunner

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("_db")]


def test_a_turn_stopped_through_another_process_is_revoked_at_the_next_heartbeat(mocker):
    truncate_all_tables()
    mocker.patch("web.runner.get_redis", return_value=fakeredis.aioredis.FakeRedis(decode_responses=True))
    mocker.patch("web.runner.config.AGENT_FALLBACK_BACKEND", "")
    mocker.patch("web.runner.session_sync")
    backend = FakeBackend()
    mocker.patch("web.runner.get_agent", return_value=backend)
    conv_id = store.create_conversation(user_id="alice@example.com").id
    question = store.start_turn(conv_id, "[hang] q0")
    playing, stopping = TaskRunner(), TaskRunner()

    async def scenario():
        await playing.submit(conv_id, question.id, question.content)
        loops = [asyncio.create_task(playing._consumer_loop())]
        async with asyncio.timeout(10):
            while not backend.is_running(conv_id):
                await asyncio.sleep(0.02)
        await stopping.cancel(conv_id)
        after_stop = store.get_conversation(conv_id, include_messages=False).needs_response, backend.is_running(conv_id)
        loops.append(asyncio.create_task(playing._heartbeat_loop()))
        async with asyncio.timeout(10):
            while playing._running:
                await asyncio.sleep(0.02)
        for loop in loops:
            loop.cancel()
        await asyncio.gather(*loops, return_exceptions=True)
        return after_stop

    assert asyncio.run(scenario()) == (False, True)
    assert not backend.is_running(conv_id)
    assert [(m.type, m.content) for m in store.get_conversation(conv_id).messages] == [
        ("user", "[hang] q0"),
        ("assistant", "*Interrompu.*"),
    ]
    with get_db() as session:
        assert session.scalars(select(Turn.outcome).where(Turn.conversation_id == conv_id)).all() == ["stopped"]


def test_a_resend_after_such_a_stop_is_played_only_once_the_stopped_engine_has_let_go(mocker):
    truncate_all_tables()
    mocker.patch("web.runner.get_redis", return_value=fakeredis.aioredis.FakeRedis(decode_responses=True))
    mocker.patch("web.runner.config.AGENT_FALLBACK_BACKEND", "")
    mocker.patch("web.runner.session_sync")
    backend = FakeBackend()
    mocker.patch("web.runner.get_agent", return_value=backend)
    conv_id = store.create_conversation(user_id="alice@example.com").id
    question = store.start_turn(conv_id, "[hang] q0")
    playing, stopping = TaskRunner(), TaskRunner()

    def statuses() -> list[str]:
        with get_db() as session:
            return session.scalars(select(Turn.status).where(Turn.conversation_id == conv_id).order_by(Turn.id)).all()

    async def scenario():
        await playing.submit(conv_id, question.id, question.content)
        loops = [asyncio.create_task(playing._consumer_loop())]
        async with asyncio.timeout(10):
            while not backend.is_running(conv_id):
                await asyncio.sleep(0.02)
        await stopping.cancel(conv_id)
        resent = store.start_turn(conv_id, "q1")
        await stopping.submit(conv_id, resent.id, resent.content)
        loops.append(asyncio.create_task(stopping._consumer_loop()))
        await asyncio.sleep(1.2)
        while_the_first_engine_lives = backend.is_running(conv_id), statuses()
        loops.append(asyncio.create_task(playing._heartbeat_loop()))
        async with asyncio.timeout(10):
            while statuses() != ["done", "done"]:
                await asyncio.sleep(0.02)
        for loop in loops:
            loop.cancel()
        await asyncio.gather(*loops, return_exceptions=True)
        return while_the_first_engine_lives

    assert asyncio.run(scenario()) == (True, ["done", "pending"])
    assert [m.content for m in store.get_conversation(conv_id).messages][-1] == "Réponse factice : q1"


class LingeringBackend(FakeBackend):
    """Un moteur qui rend encore une ligne après l'arrêt, puis met du temps à se ranger, comme un CLI qui dépose sa session."""

    def __init__(self):
        super().__init__()
        self.seen: list[tuple[str, str]] = []

    async def send_message(self, conversation_id, message, history, session_id=None, user_email=None):
        self.seen.append(("start", message))
        try:
            async for event in super().send_message(conversation_id, message, history, session_id, user_email):
                yield event
            yield AgentMessage(type="assistant", content="ligne restée dans le tampon")
        finally:
            await asyncio.sleep(0.5)
            self.seen.append(("put away", message))


def test_the_next_turn_starts_only_after_the_stopped_engine_has_put_itself_away(mocker):
    truncate_all_tables()
    mocker.patch("web.runner.get_redis", return_value=fakeredis.aioredis.FakeRedis(decode_responses=True))
    mocker.patch("web.runner.config.AGENT_FALLBACK_BACKEND", "")
    mocker.patch("web.runner.session_sync")
    backend = LingeringBackend()
    mocker.patch("web.runner.get_agent", return_value=backend)
    conv_id = store.create_conversation(user_id="alice@example.com").id
    question = store.start_turn(conv_id, "[hang] q0")
    runner = TaskRunner()

    async def scenario():
        await runner.submit(conv_id, question.id, question.content)
        consumer = asyncio.create_task(runner._consumer_loop())
        async with asyncio.timeout(10):
            while not backend.is_running(conv_id):
                await asyncio.sleep(0.02)
        await runner.cancel(conv_id)
        resent = store.start_turn(conv_id, "q1")
        await runner.submit(conv_id, resent.id, resent.content)
        async with asyncio.timeout(10):
            while ("put away", "q1") not in backend.seen:
                await asyncio.sleep(0.02)
        consumer.cancel()
        await asyncio.gather(consumer, return_exceptions=True)

    asyncio.run(scenario())

    assert backend.seen == [("start", "[hang] q0"), ("put away", "[hang] q0"), ("start", "q1"), ("put away", "q1")]
