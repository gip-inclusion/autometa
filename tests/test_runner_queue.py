"""Tests de la file d'attente à la fin d'un tour dans web/runner.py, avec la vraie base : qui joue le tour suivant."""

import asyncio
import json
from datetime import timedelta

import fakeredis.aioredis
import pytest

from web import access
from web.agents.base import AgentMessage
from web.database import page_entries, store
from web.helpers import utcnow
from web.runner import EngineTurn, TaskRunner

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("_db")]

ALICE = "alice@example.com"
BOB = "bob@example.com"
CAROL = "carol@example.com"


def open_conversation(*queued: tuple[str, str]) -> str:
    """Une conversation ouverte d'Alice, son tour en cours, et les messages que d'autres y ont mis en attente."""
    conv = store.create_conversation(user_id=ALICE)
    store.update_conversation(conv.id, access=access.OPEN)
    store.start_turn(conv.id, "q0", ALICE)
    for text, author in queued:
        store.queue_message(conv.id, text, author)
    return conv.id


def make_runner(mocker, redis, *events: AgentMessage):
    """Un runner dont l'agent rend `events` puis finit, et note au nom de qui chaque tour lui est demandé."""
    asked = []

    async def send_message(message, user_email, **_):
        asked.append((message, user_email))
        for event in events:
            yield AgentMessage(type=event.type, content=event.content, raw=dict(event.raw))

    backend = mocker.MagicMock(send_message=send_message, cancel=mocker.AsyncMock())
    mocker.patch("web.runner.get_agent", return_value=backend)
    mocker.patch("web.runner.get_redis", return_value=redis)
    mocker.patch("web.runner.config.AGENT_FALLBACK_BACKEND", "")
    mocker.patch("web.runner.session_sync")
    mocker.patch("web.runner.notify_alert_channel")
    return TaskRunner(), asked


async def play(runner: TaskRunner, redis, conv_id: str, prompt: str, user: str) -> list[dict]:
    """Joue un tour comme le consommateur, puis chacun de ceux que sa fin a soumis ; rend ce qui a été soumis."""
    submitted = []
    while prompt is not None:
        task = asyncio.create_task(runner._run_agent(conv_id, prompt, user, None, EngineTurn("cli", "s1", [], 1)))
        runner._running[conv_id] = task
        await asyncio.wait_for(task, 5)
        payload = await redis.lpop("autometa:tasks")
        prompt = None
        if payload:
            submitted.append(json.loads(payload))
            prompt, user = submitted[-1]["prompt"], submitted[-1]["user_email"]
    return submitted


def returned_to(conv_id: str, *readers: str) -> dict[str, list[str]]:
    pending = store.pending_messages(conv_id)
    return {reader: [e["content"] for e in page_entries(pending, "returned", reader, ALICE)] for reader in readers}


def test_a_clean_end_submits_the_waiting_messages_of_the_one_person_under_her_name(mocker):
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    conv_id = open_conversation(("q1", ALICE), ("q2", ALICE))
    runner, asked = make_runner(mocker, redis, AgentMessage(type="assistant", content="ok", raw={}))

    submitted = asyncio.run(play(runner, redis, conv_id, "q0", ALICE))

    assert [(turn["prompt"], turn["user_email"]) for turn in submitted] == [("q2", ALICE)]
    assert asked == [("q0", ALICE), ("q2", ALICE)]
    assert not store.get_conversation(conv_id).needs_response


@pytest.mark.parametrize(
    ("queued", "turns"),
    [
        ([("de Bob", BOB)], [("de Bob", BOB)]),
        ([("de Carol", CAROL), ("de Bob", BOB)], [("de Carol", CAROL), ("de Bob", BOB)]),
        ([("Bob 1", BOB), ("Bob 2", BOB), ("d'Alice", ALICE)], [("Bob 2", BOB), ("d'Alice", ALICE)]),
    ],
    ids=["deux personnes", "trois personnes", "deux messages d'une personne"],
)
def test_a_clean_end_submits_the_next_turn_under_the_name_of_the_next_author(mocker, queued, turns):
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    conv_id = open_conversation(*queued)
    runner, asked = make_runner(mocker, redis, AgentMessage(type="assistant", content="ok", raw={}))

    submitted = asyncio.run(play(runner, redis, conv_id, "q0", ALICE))

    assert [(turn["prompt"], turn["user_email"]) for turn in submitted] == turns
    assert asked == [("q0", ALICE), *turns]
    read = store.get_conversation(conv_id)
    assert [(m.content, m.author_email) for m in read.messages if m.type == "user"] == [("q0", ALICE), *queued]
    assert (read.needs_response, read.pending_messages) == (False, [])


@pytest.mark.parametrize(
    "event",
    [
        AgentMessage(type="error", content="boom", raw={}),
        AgentMessage(type="limit", content="Limite atteinte.", raw={"reset": (utcnow() + timedelta(1)).isoformat()}),
    ],
    ids=["erreur", "limite"],
)
def test_a_turn_that_does_not_end_cleanly_submits_nothing_and_hands_each_author_their_text_back(mocker, event):
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    conv_id = open_conversation(("de Bob", BOB), ("d'Alice", ALICE), ("de Carol", CAROL))
    runner, asked = make_runner(mocker, redis, event)

    submitted = asyncio.run(play(runner, redis, conv_id, "q0", ALICE))

    assert submitted == [] and asked == [("q0", ALICE)]
    assert returned_to(conv_id, ALICE, BOB, CAROL) == {ALICE: ["d'Alice"], BOB: ["de Bob"], CAROL: ["de Carol"]}
    assert not store.get_conversation(conv_id).needs_response


@pytest.mark.parametrize("ending", ["cancel", "_recover_stuck"], ids=["arrêt", "redémarrage"])
def test_a_stop_or_a_restart_submits_nothing_and_hands_each_author_their_text_back(mocker, ending):
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    conv_id = open_conversation(("de Bob", BOB), ("d'Alice", ALICE), ("de Carol", CAROL))
    runner, _ = make_runner(mocker, redis)

    async def end():
        await (runner.cancel(conv_id) if ending == "cancel" else runner._recover_stuck(redis))
        return await redis.lrange("autometa:tasks", 0, -1)

    assert asyncio.run(end()) == []
    assert returned_to(conv_id, ALICE, BOB, CAROL) == {ALICE: ["d'Alice"], BOB: ["de Bob"], CAROL: ["de Carol"]}
    assert not store.get_conversation(conv_id).needs_response
