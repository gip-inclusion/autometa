"""Arrêter reçu par un autre processus que celui qui joue le tour : la base le clôt, le battement l'arrête."""

import asyncio

import fakeredis.aioredis
import pytest
from sqlalchemy import select

from tests.conftest import truncate_all_tables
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
