"""Tests for SSE streaming and event storage."""

import asyncio
import importlib
import json
import re
import threading
import time

import pytest

from tests.identity import signed_in
from web import conversation_html

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("_db")]


@pytest.fixture(scope="module")
def app():
    """Module-scoped FastAPI app with fresh database."""
    from web import database

    importlib.reload(database)

    from web.app import app as fastapi_app

    yield fastapi_app

    from sqlalchemy import text

    from web.db import get_db

    with get_db() as session:
        session.execute(
            text("""
            TRUNCATE TABLE messages, conversation_tags, report_tags,
                uploaded_files, cron_runs, pinned_items,
                reports, conversations, tags
                CASCADE;
        """)
        )


@pytest.fixture
def client(app):
    from starlette.testclient import TestClient

    return TestClient(app)


@pytest.fixture
def conversation(app):
    from web.database import store

    conv = store.create_conversation(user_id="test@example.com")
    store.add_message(conv.id, "user", "Hello agent")
    store.update_conversation(conv.id, needs_response=True)
    return conv


@pytest.fixture
def responded_conversation(app):
    from web.database import store

    conv = store.create_conversation(user_id="test@example.com")
    store.add_message(conv.id, "user", "Hello agent")
    store.add_message(conv.id, "assistant", "Hello! How can I help?")
    return conv


@pytest.fixture(autouse=True)
def _render_at_each_signal(monkeypatch):
    monkeypatch.setattr("web.routes.conversations.config.SSE_RENDER_INTERVAL", 0)


@pytest.fixture(autouse=True)
def looks(mocker):
    """Un jeton par regard achevé du flux : le runner simulé écrit quand le flux a lu, pas après un délai."""
    done = threading.Semaphore(0)
    look = conversation_html.Live.look

    def counted(live, running):
        try:
            return look(live, running)
        finally:
            done.release()

    mocker.patch.object(conversation_html.Live, "look", counted)
    return done


def _texts(html: str) -> list[str]:
    """The text of each block of a blocks event, or of each pill."""
    parts = re.split(r'<div class="(?:event-block|action-pill)[ "][^>]*>', html)[1:]
    return [" ".join(re.sub(r"<[^>]+>", " ", part).split()) for part in parts]


def _blocks(response) -> list[dict]:
    return [e["data"] for e in _parse_sse_events(response.content) if e["event"] == "blocks"]


def _parse_sse_events(response_data: bytes) -> list[dict]:
    events = []
    current_event = None
    current_data = None

    for line in response_data.decode("utf-8").split("\n"):
        if line.startswith("event: "):
            current_event = line[7:]
        elif line.startswith("data: "):
            current_data = line[6:]
        elif line == "" and current_event is not None:
            entry = {"event": current_event}
            if current_data:
                try:
                    entry["data"] = json.loads(current_data)
                except json.JSONDecodeError:
                    entry["data"] = current_data
            events.append(entry)
            current_event = None
            current_data = None

    return events


def _simulate_pm(looks, conv_id, messages):
    """Simulate the task runner: each message, then the end, once the stream has read what came before."""

    def _run():
        import redis as sync_redis

        from web import config
        from web.database import store

        r = sync_redis.from_url(config.REDIS_URL, decode_responses=True)
        for msg_type, content in messages:
            looks.acquire(timeout=10)
            store.add_message(conv_id, msg_type, content if isinstance(content, str) else json.dumps(content))
            r.publish(f"autometa:conv:{conv_id}", "update")
        looks.acquire(timeout=10)
        store.update_conversation(conv_id, needs_response=False)
        question_id = store.last_user_message_id(conv_id)
        r.set(f"autometa:done:{conv_id}", str(question_id), ex=600)
        r.publish(f"autometa:conv:{conv_id}", f"done:{question_id}")
        r.close()

    t = threading.Thread(target=_run, daemon=True)
    t.start()
    return t


@pytest.mark.parametrize(("after", "expected"), [(0, ["Hello agent", "Hello! How can I help?"]), (None, [])])
def test_the_stream_of_a_finished_conversation_brings_what_the_page_lacks_then_done(
    app, client, responded_conversation, after, expected
):
    from web.database import store

    last = store.get_messages_since(responded_conversation.id, 0)[-1].id
    response = client.get(
        f"/api/conversations/{responded_conversation.id}/stream?after={last if after is None else after}",
        headers={"X-Forwarded-Email": "test@example.com"},
    )
    events = [e for e in _parse_sse_events(response.content) if e["event"] != "queue"]

    assert [e["event"] for e in events] == ["blocks", "done"]
    assert _texts(events[0]["data"]["blocks"]) == expected
    assert (events[0]["data"]["settled"], events[0]["data"]["running"]) == (last, False)


@pytest.mark.parametrize(
    ("outcome", "reader", "from_slack", "retry"),
    [
        ("failed", "test@example.com", False, True),
        ("failed", "other@example.com", False, False),
        ("failed", "test@example.com", True, False),
        ("stopped", "test@example.com", False, False),
    ],
    ids=["failed", "failed, for someone who only reads", "failed, from Slack", "stopped"],
)
def test_the_end_of_a_failed_turn_offers_to_ask_again_to_who_may_write(app, client, outcome, reader, from_slack, retry):
    from web.database import store

    conv = store.create_conversation(
        user_id="test@example.com", slack_thread=("C0RETRY", "1.0") if from_slack else None
    )
    store.start_turn(conv.id, "Hello agent")
    store.close_turn(conv.id, outcome)

    response = client.get(f"/api/conversations/{conv.id}/stream", headers={"X-Forwarded-Email": reader})

    assert _parse_sse_events(response.content)[-1]["data"]["retry"] is retry


def test_sse_format_stream_ends_with_done(app, client, conversation, looks):
    """SSE stream must end with a done event."""
    t = _simulate_pm(looks, conversation.id, [("assistant", "Hello")])
    response = client.get(
        f"/api/conversations/{conversation.id}/stream",
        headers={"X-Forwarded-Email": "test@example.com"},
    )
    t.join()
    events = _parse_sse_events(response.content)
    assert events[-1]["event"] == "done"


def test_an_answer_arrives_rendered_and_whole_once_its_turn_ends(app, client, conversation, looks):
    t = _simulate_pm(looks, conversation.id, [("assistant", "## Ma réponse")])
    response = client.get(
        f"/api/conversations/{conversation.id}/stream",
        headers={"X-Forwarded-Email": "test@example.com"},
    )
    t.join()
    last = _blocks(response)[-1]

    assert 'class="event-block event-assistant event-final-answer"' in last["blocks"]
    assert "data-partial" not in last["blocks"] and "<h2 data-anchor=" in last["blocks"]
    assert (last["running"], last["status"]) == (False, "")


def test_tool_calls_arrive_as_pills_referred_to_under_the_answer(app, client, conversation, looks):
    messages = [
        ("tool_use", json.dumps({"tool": "Read", "input": {"file_path": "/tmp/x.md"}, "category": "Read: other"})),
        ("tool_result", json.dumps({"output": "data"})),
        ("assistant", "Done"),
    ]
    t = _simulate_pm(looks, conversation.id, messages)
    response = client.get(
        f"/api/conversations/{conversation.id}/stream",
        headers={"X-Forwarded-Email": "test@example.com"},
    )
    t.join()
    sent = _blocks(response)

    assert [_texts(event["pills"]) for event in sent if event["pills"]] == [["x.md FILE_PATH /tmp/x.md"]]
    # Why: a reference is sent when it comes, and again with its answer each time that one changes.
    cited = {html for event in sent for html in event["references"].values()}
    assert cited == {
        '<span class="action-footnote" data-action-index="1" title="x.md"><i class="ri-file-text-line"></i></span>'
    }
    assert "action-footnote" not in "".join(event["blocks"] for event in sent)
    assert "Outil · Read" in [event["status"] for event in sent]


def _sync_redis():
    import redis as sync_redis

    from web import config

    return sync_redis.from_url(config.REDIS_URL, decode_responses=True)


def test_race_condition_pm_writes_before_sse_connect(app, client, looks):
    from web.database import store

    conv = store.create_conversation(user_id="test@example.com")
    user_msg = store.add_message(conv.id, "user", "Hello")
    store.update_conversation(conv.id, needs_response=True)

    store.add_message(conv.id, "assistant", "Fast response")
    r = _sync_redis()
    r.publish(f"autometa:conv:{conv.id}", "update")

    t = _simulate_pm(looks, conv.id, [("assistant", "Second part")])
    response = client.get(
        f"/api/conversations/{conv.id}/stream?after={user_msg.id}",
        headers={"X-Forwarded-Email": "test@example.com"},
    )
    t.join()
    r.close()
    first = _blocks(response)[0]

    assert _texts(first["blocks"]) == ["Fast response"]
    assert "data-partial" in first["blocks"]


def test_race_condition_pm_finishes_before_sse_connect(app, client):
    from web.database import store

    conv = store.create_conversation(user_id="test@example.com")
    user_msg = store.add_message(conv.id, "user", "Hello")
    store.update_conversation(conv.id, needs_response=True)

    store.add_message(conv.id, "assistant", "Instant answer")
    r = _sync_redis()
    r.publish(f"autometa:conv:{conv.id}", "update")
    store.update_conversation(conv.id, needs_response=False)
    r.set(f"autometa:done:{conv.id}", str(user_msg.id), ex=600)
    r.publish(f"autometa:conv:{conv.id}", f"done:{user_msg.id}")
    r.close()

    response = client.get(
        f"/api/conversations/{conv.id}/stream?after={user_msg.id}",
        headers={"X-Forwarded-Email": "test@example.com"},
    )
    events = _parse_sse_events(response.content)

    assert [_texts(event["blocks"]) for event in _blocks(response)] == [["Instant answer"]]
    assert "event-final-answer" in _blocks(response)[0]["blocks"], "PM finished before SSE connect: answer not whole"
    assert events[-1]["event"] == "done"


def test_resend_after_cancel_does_not_lose_answer(app, client, looks):
    """Resending after a cancel clears the stale done key so the answer streams."""
    from web.database import store

    conv = store.create_conversation(user_id="test@example.com")
    store.add_message(conv.id, "user", "Q1")  # not the first message -> no title/tag LLM calls

    r = _sync_redis()
    r.set("autometa:done:" + conv.id, "1", ex=600)  # leftover marker from a previous cancel

    resp = client.post(
        f"/api/conversations/{conv.id}/messages",
        json={"content": "ma nouvelle question"},
        headers={"X-Forwarded-Email": "test@example.com"},
    )
    assert resp.status_code == 200
    after_id = resp.json()["after_id"]
    assert not r.exists("autometa:done:" + conv.id), "submit did not clear the stale done key"

    t = _simulate_pm(looks, conv.id, [("assistant", "Real answer")])
    response = client.get(
        f"/api/conversations/{conv.id}/stream?after={after_id}",
        headers={"X-Forwarded-Email": "test@example.com"},
    )
    t.join()
    r.close()
    assert _texts(_blocks(response)[-1]["blocks"]) == ["Real answer"], "new run's answer was lost"
    assert "data-partial" not in _blocks(response)[-1]["blocks"]


def test_needs_response_true_streams_messages(app, client, looks):
    """Conversation with needs_response=True streams PM messages."""
    from web.database import store

    conv = store.create_conversation(user_id="test@example.com")
    store.add_message(conv.id, "user", "Hello")
    store.update_conversation(conv.id, needs_response=True)

    t = _simulate_pm(looks, conv.id, [("assistant", "Response")])
    response = client.get(
        f"/api/conversations/{conv.id}/stream",
        headers={"X-Forwarded-Email": "test@example.com"},
    )
    t.join()

    assert _texts(_blocks(response)[-1]["blocks"]) == ["Response"]


def test_needs_response_update_conversation_clears_needs_response(app):
    """update_conversation(needs_response=False) works correctly."""
    from web.database import store

    conv = store.create_conversation(user_id="test@example.com")
    store.add_message(conv.id, "user", "Hello")
    store.update_conversation(conv.id, needs_response=True)

    updated = store.get_conversation(conv.id)
    assert updated.needs_response is True

    store.update_conversation(conv.id, needs_response=False)
    updated = store.get_conversation(conv.id)
    assert updated.needs_response is False


def test_append_mode_ollama_append_concatenates_without_newline(app):
    """Ollama streaming: append=True -> "".join (no newlines)."""
    from web.agents.base import AgentMessage
    from web.database import store

    conv = store.create_conversation(user_id="test@example.com")
    store.add_message(conv.id, "user", "Hello")

    assistant_text_parts = []
    assistant_msg_id = None

    for event in [
        AgentMessage(type="assistant", content="Hello ", raw={"append": True}),
        AgentMessage(type="assistant", content="world!", raw={"append": True}),
    ]:
        assistant_text_parts.append(str(event.content))
        append_mode = bool(getattr(event, "raw", {}).get("append"))
        full_text = "".join(assistant_text_parts) if append_mode else "\n".join(assistant_text_parts)
        if assistant_msg_id is None:
            msg = store.add_message(conv.id, "assistant", full_text)
            assistant_msg_id = msg.id
        else:
            store.update_message(assistant_msg_id, full_text)

    conv = store.get_conversation(conv.id)
    assistant_msgs = [m for m in conv.messages if m.type == "assistant"]
    assert len(assistant_msgs) == 1
    assert assistant_msgs[0].content == "Hello world!"


def test_append_mode_cli_joins_with_newlines(app):
    """CLI backend: no append flag -> "\\n".join."""
    from web.agents.base import AgentMessage
    from web.database import store

    conv = store.create_conversation(user_id="test@example.com")
    store.add_message(conv.id, "user", "Hello")

    assistant_text_parts = []
    assistant_msg_id = None

    for event in [
        AgentMessage(type="assistant", content="First paragraph"),
        AgentMessage(type="assistant", content="Second paragraph"),
    ]:
        assistant_text_parts.append(str(event.content))
        append_mode = bool(getattr(event, "raw", {}).get("append"))
        full_text = "".join(assistant_text_parts) if append_mode else "\n".join(assistant_text_parts)
        if assistant_msg_id is None:
            msg = store.add_message(conv.id, "assistant", full_text)
            assistant_msg_id = msg.id
        else:
            store.update_message(assistant_msg_id, full_text)

    conv = store.get_conversation(conv.id)
    assistant_msgs = [m for m in conv.messages if m.type == "assistant"]
    assert len(assistant_msgs) == 1
    assert assistant_msgs[0].content == "First paragraph\nSecond paragraph"


def test_assistant_text_reset_tool_use_creates_separate_assistant_messages(app):
    from web.agents.base import AgentMessage
    from web.database import store

    conv = store.create_conversation(user_id="test@example.com")
    store.add_message(conv.id, "user", "Hello")

    assistant_text_parts = []
    assistant_msg_id = None

    events = [
        AgentMessage(type="assistant", content="Let me check"),
        AgentMessage(type="tool_use", content={"tool": "Read", "input": {}}, raw={}),
        AgentMessage(type="tool_result", content={"output": "data"}, raw={}),
        AgentMessage(type="assistant", content="Here is what I found"),
    ]

    for event in events:
        if event.type == "assistant":
            assistant_text_parts.append(str(event.content))
            append_mode = bool(getattr(event, "raw", {}).get("append"))
            full_text = "".join(assistant_text_parts) if append_mode else "\n".join(assistant_text_parts)
            if assistant_msg_id is None:
                msg = store.add_message(conv.id, "assistant", full_text)
                assistant_msg_id = msg.id
            else:
                store.update_message(assistant_msg_id, full_text)

        elif event.type in ("tool_use", "tool_result"):
            if event.type == "tool_use":
                assistant_msg_id = None
                assistant_text_parts = []
            store.add_message(conv.id, event.type, json.dumps(event.content))

    conv = store.get_conversation(conv.id)
    assistant_msgs = [m for m in conv.messages if m.type == "assistant"]
    assert len(assistant_msgs) == 2
    assert assistant_msgs[0].content == "Let me check"
    assert assistant_msgs[1].content == "Here is what I found"


def test_client_disconnect_agent_survives_client_disconnect(app, conversation):
    """Agent must keep running after client disconnects mid-stream."""
    from web.database import store
    from web.routes.conversations import stream_conversation

    store.add_message(conversation.id, "assistant", "Working on it...")

    async def _run():
        response = await stream_conversation(
            conv_id=conversation.id,
            after=0,
            user_email="test@example.com",
        )
        gen = response.body_iterator
        chunks_read = 0
        async for chunk in gen:
            chunks_read += 1
            if chunks_read >= 2:
                break
        await gen.aclose()
        await asyncio.sleep(0.1)

    asyncio.run(_run())

    conv = store.get_conversation(conversation.id, include_messages=False)
    assert conv.needs_response, "Agent was stopped by client disconnect!"


def test_a_done_for_an_older_question_does_not_close_the_stream(app, client, looks):
    from web.database import store

    conv = store.create_conversation(user_id="test@example.com")
    older = store.add_message(conv.id, "user", "Première question")
    store.add_message(conv.id, "user", "Seconde question")
    store.update_conversation(conv.id, needs_response=True)

    def stale_then_real():
        r = _sync_redis()
        looks.acquire(timeout=10)
        r.publish(f"autometa:conv:{conv.id}", f"done:{older.id}")
        looks.acquire(timeout=10)
        store.add_message(conv.id, "assistant", "Réponse à la seconde")
        r.publish(f"autometa:conv:{conv.id}", "update")
        store.update_conversation(conv.id, needs_response=False)
        newest = store.last_user_message_id(conv.id)
        r.set(f"autometa:done:{conv.id}", str(newest), ex=600)
        r.publish(f"autometa:conv:{conv.id}", f"done:{newest}")
        r.close()

    t = threading.Thread(target=stale_then_real, daemon=True)
    t.start()
    response = client.get(f"/api/conversations/{conv.id}/stream", headers={"X-Forwarded-Email": "test@example.com"})
    t.join()
    events = _parse_sse_events(response.content)

    kinds = [e["event"] for e in events if e["event"] not in ("heartbeat", "queue")]
    assert kinds[-1] == "done" and set(kinds[:-1]) == {"blocks"}
    assert _texts(_blocks(response)[-1]["blocks"]) == ["Réponse à la seconde"]
    assert events[-1]["data"]["question_id"] == store.last_user_message_id(conv.id)


def test_a_block_carries_the_ids_of_its_messages(app, client, conversation, looks):
    from web.database import store

    t = _simulate_pm(looks, conversation.id, [("assistant", "Bonjour"), ("assistant", " à vous")])
    response = client.get(
        f"/api/conversations/{conversation.id}/stream", headers={"X-Forwarded-Email": "test@example.com"}
    )
    t.join()
    question, first, second = (row.id for row in store.get_messages_since(conversation.id, 0))

    assert f'data-msg-id="{first} {second}"' in _blocks(response)[-1]["blocks"]
    assert _blocks(response)[-1]["settled"] == second
    assert {event["settled"] for event in _blocks(response)[:-1]} == {question - 1}


def _grow(looks, conv_id, texts, in_a_burst=False):
    """Le runner qui écrit une réponse, l'allonge sur place à chaque texte (lu un par un, ou d'une traite), puis clôt le tour."""
    from web.database import store

    def _run():
        r = _sync_redis()
        looks.acquire(timeout=10)
        row = store.add_message(conv_id, "assistant", texts[0])
        r.publish(f"autometa:conv:{conv_id}", "update")
        for text in texts[1:]:
            if in_a_burst:
                time.sleep(0.01)
            else:
                looks.acquire(timeout=10)
            store.update_message(row.id, text)
            r.publish(f"autometa:conv:{conv_id}", "update")
        looks.acquire(timeout=10)
        store.update_conversation(conv_id, needs_response=False)
        question_id = store.last_user_message_id(conv_id)
        r.set(f"autometa:done:{conv_id}", str(question_id), ex=600)
        r.publish(f"autometa:conv:{conv_id}", f"done:{question_id}")
        r.close()

    t = threading.Thread(target=_run, daemon=True)
    t.start()
    return t


def test_an_answer_rewritten_in_place_is_sent_again_partial_until_its_turn_ends(
    app, client, conversation, looks, monkeypatch
):
    # Why: sans le sondage de secours, un signal que le flux ignorerait se voit.
    monkeypatch.setattr("web.routes.conversations.config.SSE_MESSAGE_WAIT_TIMEOUT", 60)
    t = _grow(looks, conversation.id, ["Début", "Début, puis la suite"])
    response = client.get(
        f"/api/conversations/{conversation.id}/stream", headers={"X-Forwarded-Email": "test@example.com"}
    )
    t.join()
    # Why: le premier envoi, avec la question, contient déjà la réponse si elle commence avant qu'il ne soit lu.
    answers = [event["blocks"] for event in _blocks(response) if "event-assistant" in event["blocks"]]

    assert [_texts(html)[-1] for html in answers] == ["Début", "Début, puis la suite", "Début, puis la suite"]
    assert ["data-partial" in html for html in answers] == [True, True, False]
    assert len({re.findall(r'data-msg-id="(\d+)"', html)[-1] for html in answers}) == 1


def test_an_answer_growing_faster_than_the_interval_is_rendered_less_often_but_always_at_its_end(
    app, client, conversation, monkeypatch, looks
):
    monkeypatch.setattr("web.routes.conversations.config.SSE_RENDER_INTERVAL", 0.3)
    texts = ["mot " * n for n in range(1, 31)]

    started = time.monotonic()
    t = _grow(looks, conversation.id, texts, in_a_burst=True)
    response = client.get(
        f"/api/conversations/{conversation.id}/stream", headers={"X-Forwarded-Email": "test@example.com"}
    )
    t.join()
    answers = [event["blocks"] for event in _blocks(response) if "event-assistant" in event["blocks"]]

    # Why: les trente écritures prennent plus d'un intervalle sur une base lente ; un rendu par intervalle écoulé, et la fin.
    assert 2 <= len(answers) <= (time.monotonic() - started) / 0.3 + 2
    assert _texts(answers[-1])[-1] == texts[-1].strip() and "data-partial" not in answers[-1]


def test_the_stream_rotation_sends_a_timeout_event(app, client, conversation, monkeypatch):
    monkeypatch.setattr("web.routes.conversations.config.SSE_MAX_SECONDS", 0.2)
    response = client.get(
        f"/api/conversations/{conversation.id}/stream", headers={"X-Forwarded-Email": "test@example.com"}
    )
    events = [e["event"] for e in _parse_sse_events(response.content) if e["event"] != "heartbeat"]

    assert events[-1] == "timeout"


def test_a_resumed_stream_sends_the_rows_it_missed_at_once(app, client, conversation, monkeypatch):
    from web.database import store

    monkeypatch.setattr("web.routes.conversations.config.SSE_MAX_SECONDS", 0.2)
    seen = store.last_user_message_id(conversation.id)
    store.add_message(conversation.id, "assistant", "Écrit pendant la coupure")
    response = client.get(
        f"/api/conversations/{conversation.id}/stream?after={seen}", headers={"X-Forwarded-Email": "test@example.com"}
    )
    events = [e for e in _parse_sse_events(response.content) if e["event"] not in ("heartbeat", "queue")]

    assert [e["event"] for e in events] == ["blocks", "timeout"]
    assert _texts(events[0]["data"]["blocks"]) == ["Écrit pendant la coupure"]


def test_a_turn_ending_just_before_the_stream_subscribes_closes_it_at_once(app, client, conversation, monkeypatch):
    from web.database import store
    from web.runner import runner

    subscribe = runner.subscribe

    async def end_turn_then_subscribe(conv_id):
        store.update_conversation(conv_id, needs_response=False)
        question_id = store.last_user_message_id(conv_id)
        r = _sync_redis()
        r.set(f"autometa:done:{conv_id}", str(question_id), ex=600)
        r.publish(f"autometa:conv:{conv_id}", f"done:{question_id}")
        r.close()
        return await subscribe(conv_id)

    monkeypatch.setattr(runner, "subscribe", end_turn_then_subscribe)
    response = client.get(
        f"/api/conversations/{conversation.id}/stream", headers={"X-Forwarded-Email": "test@example.com"}
    )
    events = [e["event"] for e in _parse_sse_events(response.content)]

    assert events[-1] == "done"
    assert "heartbeat" not in events


def _end_turn(conv_id, outcome, looked, patience=10):
    """Le runner qui clôt un tour, une fois la file lue par le flux : elle part dans un tour de plus, ou revient à la page."""

    def _run():
        looked.acquire(timeout=patience)
        import redis as sync_redis

        from web import config
        from web.database import store

        r = sync_redis.from_url(config.REDIS_URL, decode_responses=True)
        closed = store.close_turn(conv_id, outcome)
        if closed.next:
            r.publish(f"autometa:conv:{conv_id}", "queue")
            looked.acquire(timeout=patience)
            store.add_message(conv_id, "assistant", "Réponse groupée")
            store.close_turn(conv_id, "clean")
        question_id = store.last_user_message_id(conv_id)
        r.set(f"autometa:done:{conv_id}", str(question_id), ex=600)
        r.publish(f"autometa:conv:{conv_id}", f"done:{question_id}")
        r.close()

    t = threading.Thread(target=_run, daemon=True)
    t.start()
    return t


def _queued_stream(client, conv_id, *queued, outcome, email="test@example.com"):
    """Le flux d'un tour pendant lequel des messages attendaient, résumé en (événement, contenu)."""
    from web.database import store

    for text in queued:
        store.queue_message(conv_id, text)
    looked, others_waiting = threading.Semaphore(0), store.others_waiting

    def look(*args):
        found = others_waiting(*args)
        looked.release()
        return found

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("web.routes.conversations.store.others_waiting", look)
        # Why: sans le sondage de secours, un signal que le flux ignorerait se voit.
        patch.setattr("web.routes.conversations.config.SSE_MESSAGE_WAIT_TIMEOUT", 60)
        thread = _end_turn(conv_id, outcome, looked)
        response = client.get(f"/api/conversations/{conv_id}/stream", **signed_in(email))
        thread.join()
    summary = {
        "queue": lambda data: [*(e["content"] for e in data["queue"]), *data["others"]],
        "returned": lambda data: [e["content"] for e in data["returned"]],
        "done": lambda data: None,
        "blocks": lambda data: _texts(data["blocks"]),
    }
    return [
        (e["event"], summary[e["event"]](e["data"]))
        for e in _parse_sse_events(response.content)
        if e["event"] != "heartbeat"
    ]


def test_a_sent_queue_arrives_as_questions_in_the_same_stream(app, client, conversation):
    events = _queued_stream(client, conversation.id, "q1", "q2", outcome="clean")

    assert events == [
        ("blocks", ["Hello agent"]),
        ("queue", ["q1", "q2"]),
        ("blocks", ["q1", "q2"]),
        ("queue", []),
        ("blocks", ["Réponse groupée"]),
        ("done", None),
    ]


def test_a_returned_queue_arrives_before_the_end_of_the_turn(app, client, conversation):
    events = _queued_stream(client, conversation.id, "q1", outcome="failed")

    assert events == [
        ("blocks", ["Hello agent"]),
        ("queue", ["q1"]),
        ("queue", []),
        ("returned", ["q1"]),
        ("done", None),
    ]


def test_a_reader_learns_that_someone_has_messages_waiting_never_their_text(app, client, conversation):
    events = _queued_stream(client, conversation.id, "q1", "q2", outcome="failed", email="reader@example.com")

    assert events == [
        ("blocks", ["Hello agent"]),
        ("queue", [{"name": "test", "count": 2}]),
        ("queue", []),
        ("done", None),
    ]


def test_a_reader_with_nobody_waiting_gets_no_queue(app, client, conversation):
    events = _queued_stream(client, conversation.id, outcome="failed", email="reader@example.com")

    assert events == [("blocks", ["Hello agent"]), ("done", None)]


def test_someone_who_can_no_longer_write_is_shown_the_message_handed_back_and_keeps_it(app, client, conversation):
    from web import sharing
    from web.database import store

    store.update_conversation(conversation.id, access="open")
    store.queue_message(conversation.id, "de quelqu'un d'autre", "writer@example.com")
    store.update_conversation(conversation.id, access="shared")
    sharing.remove_member(conversation.id, "test@example.com", "writer@example.com")

    events = _queued_stream(client, conversation.id, outcome="clean", email="writer@example.com")

    assert events == [
        (
            "blocks",
            ["Hello agent", "writer a rejoint la conversation.", "writer ne fait plus partie de la conversation."],
        ),
        ("queue", ["de quelqu'un d'autre"]),
        ("queue", ["de quelqu'un d'autre"]),
        ("done", None),
    ]
    assert [e["status"] for e in store.pending_messages(conversation.id)] == ["returned"]


def test_someone_else_who_writes_sees_their_own_waiting_message_and_never_the_owner_s(app, client, conversation):
    from web.database import store

    store.update_conversation(conversation.id, access="open")
    store.queue_message(conversation.id, "de quelqu'un d'autre", "writer@example.com")

    events = _queued_stream(client, conversation.id, "q1", outcome="failed", email="writer@example.com")

    assert events == [
        ("blocks", ["Hello agent", "writer a rejoint la conversation."]),
        ("queue", ["de quelqu'un d'autre", {"name": "test", "count": 1}]),
        ("queue", []),
        ("returned", ["de quelqu'un d'autre"]),
        ("done", None),
    ]


def test_a_waiting_message_comes_with_the_html_of_its_bubble(app, client, conversation, monkeypatch):
    from web.database import store

    monkeypatch.setattr("web.routes.conversations.config.SSE_MAX_SECONDS", 0.2)
    store.queue_message(conversation.id, "**plus tard** <b>")
    response = client.get(
        f"/api/conversations/{conversation.id}/stream", headers={"X-Forwarded-Email": "test@example.com"}
    )
    waiting = next(e["data"]["queue"] for e in _parse_sse_events(response.content) if e["event"] == "queue")

    assert [(entry["content"], entry["html"]) for entry in waiting] == [
        ("**plus tard** <b>", '<div class="user-text"><p><strong>plus tard</strong> &lt;b&gt;</p>\n</div>')
    ]


def test_the_bubbles_of_a_queue_that_did_not_change_are_not_rendered_again(
    app, client, conversation, monkeypatch, mocker, looks
):
    from web.database import store
    from web.routes import conversations

    store.queue_message(conversation.id, "plus tard")
    rendered = mocker.spy(conversations, "waiting_bubbles")
    on_the_loop = []

    def render(content):
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            on_the_loop.append(False)
        else:
            on_the_loop.append(True)
        return content

    mocker.patch.object(conversations.conversation_html, "user_html", side_effect=render)

    def signal_the_queue():
        r = _sync_redis()
        looks.acquire(timeout=10)
        for _ in range(3):
            r.publish(f"autometa:conv:{conversation.id}", "queue")
            looks.acquire(timeout=10)
        monkeypatch.setattr("web.routes.conversations.config.SSE_MAX_SECONDS", 0)
        r.publish(f"autometa:conv:{conversation.id}", "update")
        r.close()

    t = threading.Thread(target=signal_the_queue, daemon=True)
    t.start()
    response = client.get(
        f"/api/conversations/{conversation.id}/stream", headers={"X-Forwarded-Email": "test@example.com"}
    )
    t.join()

    assert [e["event"] for e in _parse_sse_events(response.content)].count("queue") == 1
    assert rendered.call_count == 1
    assert on_the_loop and not any(on_the_loop)


def test_the_stream_tells_which_dashboard_has_new_files(client, conversation, looks):
    def change_then_end():
        r = _sync_redis()
        looks.acquire(timeout=10)
        r.publish("autometa:dashboards", "candidatures")
        r.close()
        _end_turn(conversation.id, "clean", threading.Semaphore(0), 0).join()

    t = threading.Thread(target=change_then_end, daemon=True)
    t.start()
    response = client.get(
        f"/api/conversations/{conversation.id}/stream", headers={"X-Forwarded-Email": "test@example.com"}
    )
    t.join()

    events = _parse_sse_events(response.content)
    assert [e["data"] for e in events if e["event"] == "dashboard"] == [{"slug": "candidatures"}]
