"""Arrêter reçu par un autre processus que celui qui joue le tour : la base le clôt, un signal ou le battement l'arrête."""

import asyncio
import threading
import time

import fakeredis.aioredis
import pytest
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from tests.conftest import truncate_all_tables
from web.agents.base import AgentMessage
from web.agents.cli import CLIBackend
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
    mocker.patch("web.runner.session_sync").get_session_path.return_value.exists.return_value = False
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
        ("assistant", "\n\n*Interrompu.*\n\n"),
    ]
    with get_db() as session:
        assert session.scalars(select(Turn.outcome).where(Turn.conversation_id == conv_id)).all() == ["stopped"]


class ReportingBackend(FakeBackend):
    """Un moteur qui enregistre un rapport dans le fil, comme le skill `save_report`, puis joue le message."""

    async def send_message(self, conversation_id, message, history, session_id=None, user_email=None, model=None):
        if "[report]" in message:
            store.add_message(conversation_id, "report", '{"report_id": 1, "title": "Bilan"}')
        async for event in super().send_message(conversation_id, message, history, session_id, user_email, model):
            yield event


@pytest.mark.parametrize(
    ("asked", "outcomes", "kinds"),
    [
        (["[report] [silent] q0"], ["clean"], ["user", "report"]),
        (["[report] q0", "[silent] q1"], ["clean", "empty"], ["user", "report", "assistant", "user", "assistant"]),
        (["[report] [error] q0"], ["failed"], ["user", "report", "assistant"]),
    ],
    ids=["rapport-seul", "rapport-du-tour-d-avant", "rapport-puis-erreur"],
)
def test_a_turn_that_saved_a_report_without_a_word_is_answered(mocker, asked, outcomes, kinds):
    truncate_all_tables()
    mocker.patch("web.runner.get_redis", return_value=fakeredis.aioredis.FakeRedis(decode_responses=True))
    mocker.patch("web.runner.config.AGENT_FALLBACK_BACKEND", "")
    mocker.patch("web.runner.session_sync").get_session_path.return_value.exists.return_value = False
    mocker.patch("web.runner.get_agent", return_value=ReportingBackend())
    conv_id = store.create_conversation(user_id="alice@example.com").id
    runner = TaskRunner()

    async def scenario():
        consumer = asyncio.create_task(runner._consumer_loop())
        for text in asked:
            question = store.start_turn(conv_id, text)
            await runner.submit(conv_id, question.id, text)
            async with asyncio.timeout(10):
                while store.get_conversation(conv_id, include_messages=False).needs_response:
                    await asyncio.sleep(0.02)
        consumer.cancel()
        await asyncio.gather(consumer, return_exceptions=True)

    asyncio.run(scenario())

    with get_db() as session:
        played = session.scalars(select(Turn.outcome).where(Turn.conversation_id == conv_id).order_by(Turn.id)).all()
    assert (played, [m.type for m in store.get_conversation(conv_id).messages]) == (outcomes, kinds)
    assert store.left_unanswered(conv_id) == (outcomes[-1] != "clean")


def test_a_resend_after_such_a_stop_is_played_only_once_the_stopped_engine_has_let_go(mocker):
    truncate_all_tables()
    mocker.patch("web.runner.get_redis", return_value=fakeredis.aioredis.FakeRedis(decode_responses=True))
    mocker.patch("web.runner.config.AGENT_FALLBACK_BACKEND", "")
    mocker.patch("web.runner.session_sync").get_session_path.return_value.exists.return_value = False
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
    """Un moteur de la forme du CLI : son `send_message` relaie une tentative qui rend encore une ligne après l'arrêt,
    puis met du temps à se ranger, comme un CLI qui dépose sa session."""

    send_message = CLIBackend.send_message

    def __init__(self):
        super().__init__()
        self.seen: list[tuple[str, str]] = []

    async def _run_attempt(self, conversation_id, message, history, session_id, user_email, outcome, model):
        self.seen.append(("start", message))
        try:
            async for event in FakeBackend.send_message(
                self, conversation_id, message, history, session_id, user_email
            ):
                yield event
            yield AgentMessage(type="assistant", content="ligne restée dans le tampon")
            outcome["exit_code"] = 0
        finally:
            await asyncio.sleep(0.5)
            self.seen.append(("put away", message))


def test_the_next_turn_starts_only_after_the_stopped_engine_has_put_itself_away(mocker):
    truncate_all_tables()
    mocker.patch("web.runner.get_redis", return_value=fakeredis.aioredis.FakeRedis(decode_responses=True))
    mocker.patch("web.runner.config.AGENT_FALLBACK_BACKEND", "")
    mocker.patch("web.runner.session_sync").get_session_path.return_value.exists.return_value = False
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


def test_a_stop_received_by_another_process_reaches_the_turn_before_its_engine_starts(mocker):
    """Arrêter sur A pendant que B prépare le tour, puis renvoyer : B ne démarre pas son moteur sur l'ancienne question."""
    truncate_all_tables()
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    mocker.patch("web.runner.get_redis", return_value=redis)
    mocker.patch("web.runner.config.AGENT_FALLBACK_BACKEND", "")
    mocker.patch("web.runner.session_sync").get_session_path.return_value.exists.return_value = False
    backend = FakeBackend()
    started = mocker.spy(backend, "send_message")
    mocker.patch("web.runner.get_agent", return_value=backend)
    # Why: le battement de B n'a pas encore vu la clôture ; seul le signal d'Arrêter peut la lui dire.
    mocker.patch.object(store, "beat", side_effect=set)
    restoring, restored = threading.Event(), threading.Event()

    def slow_restore(conv_id):
        if not restoring.is_set():
            restoring.set()
            restored.wait(10)

    mocker.patch("web.runner.uploads.restore_conversation_files", side_effect=slow_restore)
    conv_id = store.create_conversation(user_id="alice@example.com").id
    question = store.start_turn(conv_id, "[hang] q0")
    playing, stopping = TaskRunner(), TaskRunner()

    async def scenario():
        await playing.submit(conv_id, question.id, question.content)
        serving = asyncio.create_task(playing._serve())
        await asyncio.to_thread(restoring.wait, 10)
        async with asyncio.timeout(3):
            while (await redis.pubsub_numsub("autometa:revoked"))[0][1] == 0:
                await asyncio.sleep(0.01)
        await stopping.cancel(conv_id)
        resent = store.start_turn(conv_id, "q1")
        await stopping.submit(conv_id, resent.id, resent.content)
        async with asyncio.timeout(1):
            while not all(running.revoked for running in playing._running.values()):
                await asyncio.sleep(0.01)
        restored.set()
        async with asyncio.timeout(10):
            while store.get_conversation(conv_id).messages[-1].content != "Réponse factice : q1":
                await asyncio.sleep(0.02)
        serving.cancel()
        await asyncio.gather(serving, return_exceptions=True)

    asyncio.run(scenario())

    assert [call.kwargs["message"] for call in started.call_args_list] == ["q1"]
    assert [(m.type, m.content) for m in store.get_conversation(conv_id).messages] == [
        ("user", "[hang] q0"),
        ("assistant", "\n\n*Interrompu.*\n\n"),
        ("user", "q1"),
        ("assistant", "Réponse factice : q1"),
    ]


class Chatty(FakeBackend):
    """Un moteur qui appelle des outils sans fin, un à chaque passage de la boucle, jusqu'à son arrêt."""

    async def send_message(self, conversation_id, message, history, session_id=None, user_email=None, model=None):
        stop = self._stops[conversation_id] = asyncio.Event()
        try:
            while not stop.is_set():
                yield AgentMessage(type="tool_use", content={"tool": "Bash", "input": {"command": "true"}})
                await asyncio.sleep(0)
        finally:
            self._stops.pop(conversation_id, None)


def test_nothing_is_written_under_the_stop_note_when_this_process_runs_the_turn(mocker):
    truncate_all_tables()
    mocker.patch("web.runner.get_redis", return_value=fakeredis.aioredis.FakeRedis(decode_responses=True))
    mocker.patch("web.runner.config.AGENT_FALLBACK_BACKEND", "")
    mocker.patch("web.runner.config.MAX_TOOL_CALLS", 0)
    mocker.patch("web.runner.session_sync").get_session_path.return_value.exists.return_value = False
    mocker.patch("web.runner.get_agent", return_value=Chatty())
    conv_id = store.create_conversation(user_id="alice@example.com").id
    question = store.start_turn(conv_id, "q0")
    runner = TaskRunner()

    async def scenario():
        await runner.submit(conv_id, question.id, question.content)
        consumer = asyncio.create_task(runner._consumer_loop())
        async with asyncio.timeout(10):
            while len(store.get_conversation(conv_id).messages) < 5:
                await asyncio.sleep(0.01)
        await runner.cancel(conv_id)
        async with asyncio.timeout(10):
            while runner._running:
                await asyncio.sleep(0.01)
        consumer.cancel()
        await asyncio.gather(consumer, return_exceptions=True)

    asyncio.run(scenario())

    assert store.get_conversation(conv_id).messages[-1].content == "\n\n*Interrompu.*\n\n"


def stop_closing(mocker, effect):
    """La clôture d'Arrêter (sans nom de tour) passe d'abord par `effect` : retard, base injoignable."""
    close_turn = store.close_turn

    def close(conv_id, outcome, *args, **named):
        if not args:
            effect()
        return close_turn(conv_id, outcome, *args, **named)

    mocker.patch.object(store, "close_turn", side_effect=close)


def ends(conv_id: str) -> tuple[list[str], str]:
    with get_db() as session:
        outcomes = session.scalars(select(Turn.outcome).where(Turn.conversation_id == conv_id)).all()
    return outcomes, store.get_conversation(conv_id).messages[-1].content


@pytest.mark.parametrize("named", [True, False], ids=["page naming its question", "no question named"])
def test_a_turn_reaching_its_own_close_before_a_slow_stop_ends_interrupted(mocker, named):
    truncate_all_tables()
    mocker.patch("web.runner.get_redis", return_value=fakeredis.aioredis.FakeRedis(decode_responses=True))
    mocker.patch("web.runner.config.AGENT_FALLBACK_BACKEND", "")
    mocker.patch("web.runner.config.MAX_TOOL_CALLS", 0)
    mocker.patch("web.runner.session_sync").get_session_path.return_value.exists.return_value = False
    mocker.patch("web.runner.get_agent", return_value=Chatty())
    stop_closing(mocker, lambda: time.sleep(0.3))
    conv_id = store.create_conversation(user_id="alice@example.com").id
    question = store.start_turn(conv_id, "q0")
    runner = TaskRunner()

    async def scenario():
        await runner.submit(conv_id, question.id, question.content)
        consumer = asyncio.create_task(runner._consumer_loop())
        async with asyncio.timeout(10):
            while len(store.get_conversation(conv_id).messages) < 5:
                await asyncio.sleep(0.01)
        stopped = await runner.cancel(conv_id, question.id if named else None)
        async with asyncio.timeout(10):
            while runner._running:
                await asyncio.sleep(0.01)
        consumer.cancel()
        await asyncio.gather(consumer, return_exceptions=True)
        return stopped

    assert asyncio.run(scenario()) is True
    assert ends(conv_id) == (["stopped"], "\n\n*Interrompu.*\n\n")


def database_down():
    raise OperationalError("close_turn", {}, Exception("base injoignable"))


@pytest.mark.parametrize(
    "effect", [lambda: time.sleep(0.3), database_down], ids=["slow stop", "stop whose close fails"]
)
def test_a_turn_stopped_while_it_prepares_ends_interrupted_whoever_closes_it(mocker, effect):
    truncate_all_tables()
    mocker.patch("web.runner.get_redis", return_value=fakeredis.aioredis.FakeRedis(decode_responses=True))
    mocker.patch("web.runner.config.AGENT_FALLBACK_BACKEND", "")
    mocker.patch("web.runner.session_sync").get_session_path.return_value.exists.return_value = False
    mocker.patch("web.runner.get_agent", return_value=FakeBackend())
    stop_closing(mocker, effect)
    preparing, prepared = threading.Event(), threading.Event()

    def slow_restore(conv_id):
        preparing.set()
        prepared.wait(10)

    mocker.patch("web.runner.uploads.restore_conversation_files", side_effect=slow_restore)
    conv_id = store.create_conversation(user_id="alice@example.com").id
    question = store.start_turn(conv_id, "q0")
    runner = TaskRunner()

    async def scenario():
        await runner.submit(conv_id, question.id, question.content)
        consumer = asyncio.create_task(runner._consumer_loop())
        await asyncio.to_thread(preparing.wait, 10)
        stop = asyncio.create_task(runner.cancel(conv_id, question.id))
        await asyncio.sleep(0.05)
        prepared.set()
        await asyncio.gather(stop, return_exceptions=True)
        async with asyncio.timeout(10):
            while runner._running:
                await asyncio.sleep(0.01)
        consumer.cancel()
        await asyncio.gather(consumer, return_exceptions=True)

    asyncio.run(scenario())

    assert ends(conv_id) == (["stopped"], "\n\n*Interrompu.*\n\n")


def test_a_stale_stop_naming_a_turn_already_stopped_is_told_nothing_runs(mocker):
    truncate_all_tables()
    mocker.patch("web.runner.get_redis", return_value=fakeredis.aioredis.FakeRedis(decode_responses=True))
    mocker.patch("web.runner.config.AGENT_FALLBACK_BACKEND", "")
    mocker.patch("web.runner.session_sync").get_session_path.return_value.exists.return_value = False
    backend = FakeBackend()
    mocker.patch("web.runner.get_agent", return_value=backend)
    conv_id = store.create_conversation(user_id="alice@example.com").id
    question = store.start_turn(conv_id, "[hang] q0")
    playing, other = TaskRunner(), TaskRunner()

    async def scenario():
        await playing.submit(conv_id, question.id, question.content)
        consumer = asyncio.create_task(playing._consumer_loop())
        async with asyncio.timeout(10):
            while not backend.is_running(conv_id):
                await asyncio.sleep(0.02)
        mocker.patch.object(backend, "cancel", side_effect=lambda conv: asyncio.sleep(0))
        await other.cancel(conv_id, question.id)
        for running in playing._running.values():
            running.revoked = True
        resent = store.start_turn(conv_id, "q1")
        await other.submit(conv_id, resent.id, resent.content)
        stale = await playing.cancel(conv_id, question.id)
        consumer.cancel()
        await asyncio.gather(consumer, return_exceptions=True)
        return stale

    assert asyncio.run(scenario()) is False
    with get_db() as session:
        statuses = session.scalars(select(Turn.status).where(Turn.conversation_id == conv_id).order_by(Turn.id)).all()
    assert statuses == ["done", "pending"]
