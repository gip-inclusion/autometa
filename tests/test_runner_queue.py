"""Tests de la file d'attente à la fin d'un tour dans web/runner.py, avec la vraie base : qui joue le tour suivant."""

import asyncio
from datetime import timedelta

import fakeredis.aioredis
import pytest
from sqlalchemy import select

from tests.conftest import truncate_all_tables
from web import access, sharing
from web.agents.base import AgentMessage
from web.database import page_entries, store
from web.db import get_db
from web.helpers import utcnow
from web.models import Turn
from web.runner import Running, TaskRunner

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("_db")]

ALICE = "alice@example.com"
BOB = "bob@example.com"
CAROL = "carol@example.com"


def open_conversation(*queued: tuple[str, str]) -> str:
    """Une conversation ouverte d'Alice, son tour prêt à jouer, et les messages que d'autres y ont mis en attente."""
    # Why: un tour se prend dans toute la base, y compris celui qu'un autre test y aurait laissé prêt.
    truncate_all_tables()
    conv = store.create_conversation(user_id=ALICE)
    store.update_conversation(conv.id, access=access.OPEN)
    store.submit_turn(conv.id, store.start_turn(conv.id, "q0", ALICE).id, "q0")
    for text, author in queued:
        store.queue_message(conv.id, text, author)
    return conv.id


def make_runner(mocker, redis, *events: AgentMessage):
    """Un runner dont l'agent rend `events` puis finit, et note au nom de qui chaque tour lui est demandé."""
    asked = []

    async def send_message(message, user_email, **_):
        # Why: au changement de personne, la demande arrive sous la note d'Autometa qui dit qui écrit.
        asked.append((message.rpartition("Le message reçu suit.\n\n")[2], user_email))
        for event in events:
            yield AgentMessage(type=event.type, content=event.content, raw=dict(event.raw))

    backend = mocker.MagicMock(send_message=send_message, cancel=mocker.AsyncMock())
    mocker.patch("web.runner.get_agent", return_value=backend)
    mocker.patch("web.runner.get_redis", return_value=redis)
    mocker.patch("web.runner.config.AGENT_FALLBACK_BACKEND", "")
    mocker.patch("web.runner.session_sync")
    mocker.patch("web.runner.notify_alert_channel")
    return TaskRunner(), asked


async def play(runner: TaskRunner) -> list[tuple[str, str]]:
    """Joue comme le consommateur le tour prêt, puis chacun de ceux que sa fin a ouverts ; rend ces tours ouverts."""
    played = []
    while turn := store.take_turn("w"):
        played.append((turn.prompt, turn.user))
        running = Running(turn)
        runner._running[turn.id] = running
        await asyncio.wait_for(runner._run_turn(running), 5)
    return played[1:]


def turns(conv_id: str) -> list[tuple[str, str]]:
    """Chaque tour de la conversation, dans l'ordre : au nom de qui il a tourné, et comment il a fini."""
    with get_db() as session:
        rows = session.execute(
            select(Turn.user_email, Turn.outcome).where(Turn.conversation_id == conv_id).order_by(Turn.id)
        )
        return [tuple(row) for row in rows]


def returned_to(conv_id: str, *readers: str) -> dict[str, list[str]]:
    pending = store.pending_messages(conv_id)
    return {reader: [e["content"] for e in page_entries(pending, "returned", reader, ALICE)] for reader in readers}


def test_a_clean_end_submits_the_waiting_messages_of_the_one_person_under_her_name(mocker):
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    conv_id = open_conversation(("q1", ALICE), ("q2", ALICE))
    runner, asked = make_runner(mocker, redis, AgentMessage(type="assistant", content="ok", raw={}))

    submitted = asyncio.run(play(runner))

    assert submitted == [("q2", ALICE)]
    assert asked == [("q0", ALICE), ("q2", ALICE)]
    assert turns(conv_id) == [(ALICE, "clean"), (ALICE, "clean")]
    assert not store.get_conversation(conv_id).needs_response


@pytest.mark.parametrize(
    ("queued", "following"),
    [
        ([("de Bob", BOB)], [("de Bob", BOB)]),
        ([("de Carol", CAROL), ("de Bob", BOB)], [("de Carol", CAROL), ("de Bob", BOB)]),
        ([("Bob 1", BOB), ("Bob 2", BOB), ("d'Alice", ALICE)], [("Bob 2", BOB), ("d'Alice", ALICE)]),
    ],
    ids=["deux personnes", "trois personnes", "deux messages d'une personne"],
)
def test_a_clean_end_submits_the_next_turn_under_the_name_of_the_next_author(mocker, queued, following):
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    conv_id = open_conversation(*queued)
    runner, asked = make_runner(mocker, redis, AgentMessage(type="assistant", content="ok", raw={}))

    submitted = asyncio.run(play(runner))

    assert submitted == following
    assert asked == [("q0", ALICE), *following]
    assert turns(conv_id) == [(ALICE, "clean"), *((author, "clean") for _, author in following)]
    read = store.get_conversation(conv_id)
    assert [(m.content, m.author_email) for m in read.messages if m.type == "user"] == [("q0", ALICE), *queued]
    assert (read.needs_response, read.pending_messages) == (False, [])


def test_a_chained_turn_stopped_before_it_started_never_runs_and_the_next_question_runs_in_its_author_s_name(mocker):
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    conv_id = open_conversation(("de Bob", BOB))
    runner, asked = make_runner(mocker, redis, AgentMessage(type="assistant", content="ok", raw={}))

    async def scenario():
        running = Running(store.take_turn("w"))
        runner._running[running.turn.id] = running
        await asyncio.wait_for(runner._run_turn(running), 5)
        await runner.cancel(conv_id)
        store.submit_turn(conv_id, store.start_turn(conv_id, "de Carol", CAROL).id, "de Carol")
        return await play(runner)

    asyncio.run(scenario())

    assert asked == [("q0", ALICE), ("de Carol", CAROL)]
    assert turns(conv_id) == [(ALICE, "clean"), (BOB, "stopped"), (CAROL, "clean")]
    assert not store.get_conversation(conv_id).needs_response


def test_the_turn_of_someone_removed_while_it_waited_is_never_played_and_the_queue_goes_on(mocker):
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    conv_id = open_conversation(("de Bob", BOB), ("d'Alice", ALICE))
    runner, asked = make_runner(mocker, redis, AgentMessage(type="assistant", content="ok", raw={}))

    async def scenario():
        running = Running(store.take_turn("w"))
        runner._running[running.turn.id] = running
        await asyncio.wait_for(runner._run_turn(running), 5)
        store.update_conversation(conv_id, access=access.SHARED)
        sharing.remove_member(conv_id, ALICE, BOB)
        consumer = asyncio.create_task(runner._consumer_loop())
        for _ in range(100):
            if not store.get_conversation(conv_id, include_messages=False).needs_response:
                break
            await asyncio.sleep(0.05)
        consumer.cancel()

    asyncio.run(scenario())

    assert asked == [("q0", ALICE), ("d'Alice", ALICE)]
    assert turns(conv_id) == [(ALICE, "clean"), (BOB, "refused"), (ALICE, "clean")]
    said = [m.content for m in store.get_conversation(conv_id).messages if m.type in ("user", "assistant")]
    assert said[2:5] == [
        "de Bob",
        "\n\n*Non envoyé : son auteur ne peut plus écrire dans cette conversation.*\n\n",
        "d'Alice",
    ]


def test_a_clean_end_plays_another_person_s_slack_mention_in_their_name_and_signals_the_end_only_after_it(mocker):
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    conv_id = open_conversation()
    store.queue_message(conv_id, "de Bob", slack='{"messages": []}', author=BOB, slack_user="U2")
    store.queue_message(conv_id, "d'Alice", ALICE)
    runner, asked = make_runner(mocker, redis, AgentMessage(type="assistant", content="ok", raw={}))
    ended = mocker.spy(runner, "notify_done")

    submitted = asyncio.run(play(runner))

    assert submitted == [("de Bob", BOB), ("d'Alice", ALICE)]
    assert turns(conv_id) == [(ALICE, "clean"), (BOB, "clean"), (ALICE, "clean")]
    ended.assert_awaited_once_with(conv_id, store.last_user_message_id(conv_id))


@pytest.mark.parametrize(
    ("event", "outcome"),
    [
        (AgentMessage(type="error", content="boom", raw={}), "failed"),
        (
            AgentMessage(
                type="limit", content="Limite atteinte.", raw={"reset": (utcnow() + timedelta(1)).isoformat()}
            ),
            "limit",
        ),
    ],
    ids=["erreur", "limite"],
)
def test_a_turn_that_does_not_end_cleanly_submits_nothing_and_hands_each_author_their_text_back(mocker, event, outcome):
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    conv_id = open_conversation(("de Bob", BOB), ("d'Alice", ALICE), ("de Carol", CAROL))
    runner, asked = make_runner(mocker, redis, event)

    submitted = asyncio.run(play(runner))

    assert submitted == [] and asked == [("q0", ALICE)]
    assert turns(conv_id) == [(ALICE, outcome)]
    assert returned_to(conv_id, ALICE, BOB, CAROL) == {ALICE: ["d'Alice"], BOB: ["de Bob"], CAROL: ["de Carol"]}
    assert not store.get_conversation(conv_id).needs_response


@pytest.mark.parametrize(
    ("ending", "outcome"), [("cancel", "stopped"), ("sweep", "lost")], ids=["arrêt", "redémarrage"]
)
def test_a_stop_or_a_restart_submits_nothing_and_hands_each_author_their_text_back(mocker, ending, outcome):
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    conv_id = open_conversation(("de Bob", BOB), ("d'Alice", ALICE), ("de Carol", CAROL))
    runner, _ = make_runner(mocker, redis)

    async def end():
        # Why: le tour est pris par un processus qui ne bat plus ; après un redémarrage, le balayage le trouve muet.
        store.take_turn("gone")
        if ending == "cancel":
            return await runner.cancel(conv_id)
        for lost in store.lost_turns([], 0, 60, 900):
            await runner._release(*lost)

    asyncio.run(end())

    assert store.take_turn("w") is None
    assert turns(conv_id) == [(ALICE, outcome)]
    assert returned_to(conv_id, ALICE, BOB, CAROL) == {ALICE: ["d'Alice"], BOB: ["de Bob"], CAROL: ["de Carol"]}
    assert not store.get_conversation(conv_id).needs_response
