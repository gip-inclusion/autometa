"""The stream of a running turn stops for whoever loses the right to read the conversation."""

import asyncio
import json
import time

import httpx
import pytest

from tests.identity import signed_in
from tests.module_copy import module_copy
from web import access, conversation_html, sharing, users
from web.database import store
from web.redis_conn import get_redis
from web.routes import conversations
from web.runner import runner
from web.stores.turns import FAILED

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("_db")]

OWNER, READER, ADMIN = "alice@example.org", "bob@example.org", "boss@example.org"
GUEST, STAYER = "chloe@example.org", "dan@example.org"
API = "/api/conversations/{}"
BEFORE, AFTER = "written before the change", "written after the change"
SAW_BEFORE: set[str] = set()


@pytest.fixture(autouse=True)
def instance(mocker, monkeypatch):
    users.noted.clear()
    mocker.patch("web.config.ADMIN_USERS", [ADMIN])
    monkeypatch.setattr("web.config.SSE_RENDER_INTERVAL", 0)
    for email in (OWNER, READER, ADMIN, GUEST, STAYER):
        users.seen(email)
    SAW_BEFORE.clear()
    look = conversation_html.Live.look

    def noted(live, running):
        shown = look(live, running)
        if shown and any(BEFORE in block["html"] for block in shown["blocks"]):
            SAW_BEFORE.add(live.reader)
        return shown

    monkeypatch.setattr(conversation_html.Live, "look", noted)


def running(level: str, *members: str) -> str:
    """A conversation of this level whose turn is running."""
    conv_id = store.create_conversation(user_id=OWNER).id
    for member in members:
        sharing.add_member(conv_id, OWNER, member)
    store.update_conversation(conv_id, access=level)
    store.start_turn(conv_id, "question", OWNER)
    return conv_id


async def say(conv_id: str, text: str) -> None:
    """The agent writes a line of its answer and signals it, as the runner does."""
    store.add_message(conv_id, "assistant", text)
    await runner.notify(conv_id)


async def listening(conv_id: str, readers: int) -> None:
    redis = await get_redis()
    while (await redis.pubsub_numsub(f"autometa:conv:{conv_id}"))[0][1] < readers:
        await asyncio.sleep(0.01)


def events(response) -> list[tuple[str, str]]:
    """What a stream carried, heartbeats aside: the name of each event and the HTML of its blocks."""
    assert response.status_code == 200
    found = []
    for chunk in response.text.split("\n\n"):
        if chunk.strip():
            name, data = chunk.removeprefix("event: ").split("\ndata: ")
            found.append((name, json.loads(data).get("blocks", "")))
    return [event for event in found if event[0] not in ("heartbeat", "queue")]


def streams(app, conv_id: str, readers: list[str], change, ends: bool = True) -> dict[str, list[tuple[str, str]]]:
    """What each reader's stream carries of a turn during which `change` happens, then the answer goes on and ends."""

    async def play():
        client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
            headers={"Sec-Fetch-Site": "same-origin"},
            timeout=30,
        )
        async with client:
            reading = [
                asyncio.create_task(client.get(API.format(conv_id) + "/stream", **signed_in(email)))
                for email in readers
            ]
            await listening(conv_id, len(readers))
            await say(conv_id, BEFORE)
            async with asyncio.timeout(10):
                while not SAW_BEFORE >= set(readers):
                    await asyncio.sleep(0.01)
            await change(client)
            if ends:
                await say(conv_id, AFTER)
                store.close_turn(conv_id, FAILED)
                await runner.notify_done(conv_id, store.last_user_message_id(conv_id))
            return await asyncio.gather(*reading)

    return dict(zip(readers, map(events, asyncio.run(play())), strict=True))


def carried(stream: list[tuple[str, str]]) -> tuple[bool, bool, str]:
    """Whether a stream carried the line written before the change, the one written after, and how it ended."""
    html = "".join(blocks for _, blocks in stream)
    return BEFORE in html, AFTER in html, stream[-1][0]


def set_restricted(conv_id: str):
    async def change(client):
        r = await client.put(API.format(conv_id) + "/access", json={"access": "restricted"}, **signed_in(OWNER))
        assert r.status_code == 200

    return change


def remove(conv_id: str, member: str):
    async def change(client):
        r = await client.delete(API.format(conv_id) + "/members/" + member, **signed_in(OWNER))
        assert r.status_code == 200

    return change


def test_a_reader_of_a_conversation_set_private_during_its_turn_is_refused_and_reads_nothing_more(app):
    conv_id = running(access.SHARED)

    seen = streams(app, conv_id, [READER, OWNER, ADMIN], set_restricted(conv_id))

    assert carried(seen[READER]) == (True, False, "refused")
    assert carried(seen[OWNER]) == (True, True, "done")
    assert carried(seen[ADMIN]) == (True, True, "done")


def test_a_member_removed_during_a_turn_is_refused_and_those_who_stay_read_it_to_its_end(app):
    conv_id = running(access.RESTRICTED, GUEST, STAYER)

    seen = streams(app, conv_id, [GUEST, STAYER, OWNER, ADMIN], remove(conv_id, GUEST))

    assert carried(seen[GUEST]) == (True, False, "refused")
    assert [carried(seen[email]) for email in (STAYER, OWNER, ADMIN)] == [(True, True, "done")] * 3


def test_a_member_who_leaves_during_a_turn_is_refused(app):
    conv_id = running(access.RESTRICTED, GUEST)

    async def leave(client):
        r = await client.delete(API.format(conv_id) + "/membership", **signed_in(GUEST))
        assert r.status_code == 200

    seen = streams(app, conv_id, [GUEST, OWNER], leave)

    assert carried(seen[GUEST]) == (True, False, "refused")
    assert carried(seen[OWNER]) == (True, True, "done")


def test_a_reader_of_a_conversation_deleted_during_its_turn_reads_nothing_more(app):
    conv_id = running(access.SHARED)

    async def delete(client):
        store.delete_conversation(conv_id)
        await runner.notify(conv_id, "queue")

    seen = streams(app, conv_id, [READER], delete, ends=False)

    assert carried(seen[READER]) == (True, False, "refused")


def test_a_reader_is_refused_within_the_fallback_interval_when_no_signal_tells_of_the_change(app, mocker):
    conv_id = running(access.SHARED)
    # Why: the five seconds between two judgements pass forty times faster for the stream, not for the event loop.
    module_copy(mocker, conversations, "time", monotonic=lambda: time.monotonic() * 40)

    async def unsignalled(client):
        sharing.set_access(conv_id, OWNER, access.RESTRICTED)

    started = time.monotonic()
    seen = streams(app, conv_id, [READER], unsignalled, ends=False)

    assert carried(seen[READER]) == (True, False, "refused")
    assert time.monotonic() - started < 5


@pytest.mark.parametrize(
    ("method", "path", "actor", "sent"),
    [
        ("PUT", "/access", OWNER, {"json": {"access": "restricted"}}),
        ("DELETE", "/members/" + GUEST, OWNER, {}),
        ("DELETE", "/membership", GUEST, {}),
    ],
    ids=["set the level", "remove a member", "leave"],
)
def test_each_gesture_that_can_end_a_right_to_read_signals_the_streams_of_the_conversation(
    client, mocker, method, path, actor, sent
):
    conv_id = running(access.SHARED, GUEST)
    notify = mocker.patch.object(conversations.runner, "notify", mocker.AsyncMock())

    r = client.request(method, API.format(conv_id) + path, **sent, **signed_in(actor))

    assert r.status_code == 200
    notify.assert_awaited_once_with(conv_id, "queue")
