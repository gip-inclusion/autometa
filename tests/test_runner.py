"""Tests for web/runner.py — Redis-based TaskRunner."""

import asyncio
import json
import logging
import socket

import fakeredis.aioredis
import pytest
from sqlalchemy.exc import SQLAlchemyError

from web import complexity
from web.agents.base import AgentMessage
from web.database import Message
from web.redis_conn import get_redis
from web.runner import (
    EngineTurn,
    RunUsage,
    TaskRunner,
    _check_failure,
    _persist_failure,
    _record_span_usage,
    _record_thinking_tail,
    _record_usage,
    _serialize_tool_event,
)


async def _noop_stream(*args, **kwargs):
    return
    yield  # noqa: F841


@pytest.fixture
def fake_redis():
    return fakeredis.aioredis.FakeRedis(decode_responses=True)


@pytest.fixture(autouse=True)
def _no_fallback_backend(mocker):
    # Why: _run_agent rejoue le tour sur le moteur de secours ; ces tests supposent une passe unique
    # et ne doivent pas dépendre d'un AGENT_FALLBACK_BACKEND exporté dans l'environnement.
    mocker.patch("web.runner.config.AGENT_FALLBACK_BACKEND", "")


def patch_store(mocker):
    """Le store du runner, sans message en attente à la fin des tours."""
    store = mocker.patch("web.runner.store")
    store.end_turn.return_value = []
    return store


def make_runner(mocker, fake_redis, max_concurrent=2):
    mock_backend = mocker.MagicMock()
    mock_backend.send_message = _noop_stream
    mock_backend.cancel = mocker.AsyncMock()
    mocker.patch("web.runner.get_agent", return_value=mock_backend)
    mocker.patch("web.runner.get_redis", return_value=fake_redis)
    mocker.patch("web.runner.config.MAX_CONCURRENT_AGENTS", max_concurrent)
    mocker.patch("web.runner.session_sync")
    mocker.patch("web.runner.prepare_turn", return_value=make_turn())
    mocker.patch("web.runner.uploads")
    r = TaskRunner()
    # Why: production has no `backend` attribute anymore — get_agent above always resolves
    # to mock_backend regardless of name, so this lets the 19 existing `r.backend.*` mutation
    # sites keep reaching the object production actually calls.
    r.backend = mock_backend
    return r


def make_turn(backend="cli", session_id="s1", history=None, question_id=1):
    return EngineTurn(backend, session_id, history or [], question_id)


def make_event(type, content, raw=None):
    return AgentMessage(type=type, content=content, raw=raw or {})


@pytest.fixture
def runner(mocker, fake_redis):
    return make_runner(mocker, fake_redis)


def test_submit_pushes_to_redis(runner, fake_redis):
    async def _run():
        await runner.submit("c1", "hello", [], session_id="sess-1")
        tasks = await fake_redis.lrange("autometa:tasks", 0, -1)
        assert len(tasks) == 1
        payload = json.loads(tasks[0])
        assert payload["conv_id"] == "c1"
        assert payload["prompt"] == "hello"
        assert payload["session_id"] == "sess-1"

    asyncio.run(_run())


def test_run_agent_forwards_user_email_to_backend(runner, mocker):
    captured = {}

    async def capturing_stream(**kwargs):
        captured.update(kwargs)
        return
        yield

    runner.backend.send_message = capturing_stream
    patch_store(mocker)

    async def _run():
        await runner._run_agent("c1", "prompt", "alice@example.com", None, make_turn("cli"))

    asyncio.run(_run())

    assert captured["conversation_id"] == "c1"
    assert captured["user_email"] == "alice@example.com"


def test_run_agent_asks_get_agent_for_the_backend_it_is_given(runner, mocker):
    calls = []

    def fake_get_agent(name):
        calls.append(name)
        backend = mocker.MagicMock()
        backend.send_message = _noop_stream
        return backend

    mocker.patch("web.runner.get_agent", side_effect=fake_get_agent)
    patch_store(mocker)

    async def _run():
        await runner._run_agent("c1", "prompt", None, None, make_turn("cli-ollama"))

    asyncio.run(_run())

    assert calls == ["cli-ollama"]


def test_run_agent_restores_the_attachments_before_the_engine_runs(runner, mocker):
    order = []
    uploads = mocker.patch("web.runner.uploads")
    uploads.restore_conversation_files.side_effect = lambda conv_id: order.append(("restore", conv_id))
    mocker.patch("web.runner.get_agent", side_effect=lambda name: order.append(("engine", name)) or runner.backend)
    patch_store(mocker)

    asyncio.run(runner._run_agent("c1", "prompt", None, None, make_turn("cli")))

    assert order[:2] == [("restore", "c1"), ("engine", "cli")]


def test_consumer_loop_prepares_the_turn_for_the_picked_backend(mocker, fake_redis):
    """The turn (session, catch-up) must be built for the backend pick_backend chose, then run as is."""
    runner = make_runner(mocker, fake_redis)
    mock_store = patch_store(mocker)
    mock_store.get_conversation.return_value = mocker.MagicMock(needs_response=True)
    mocker.patch("web.runner.pick_backend", return_value="cli-ollama")
    turn = make_turn("cli-ollama", "sess-engine")
    prepare = mocker.patch("web.runner.prepare_turn", return_value=turn)
    run_agent = mocker.patch.object(runner, "_run_agent", new=mocker.AsyncMock())

    async def _run():
        await fake_redis.rpush(
            "autometa:tasks",
            json.dumps({
                "conv_id": "c1",
                "prompt": "hi",
                "history": [],
                "session_id": "sess-payload",
                "user_email": None,
            }),
        )
        consumer = asyncio.create_task(runner._consumer_loop())
        await asyncio.sleep(0.3)
        consumer.cancel()
        await asyncio.gather(consumer, return_exceptions=True)

    asyncio.run(_run())

    prepare.assert_called_once_with("c1", "cli-ollama")
    run_agent.assert_called_once_with("c1", "hi", None, {}, turn)


def test_cancel_publishes_and_updates_db(runner, mocker):
    mock_store = patch_store(mocker)

    async def _run():
        await runner.cancel("c1")
        mock_store.end_turn.assert_called_with("c1", flush=False)
        mock_store.add_message.assert_called_with("c1", "assistant", "*Interrompu.*")

    asyncio.run(_run())


def test_cancel_clears_needs_response_before_backend_cancel_completes(runner, mocker):
    """Cancel must mark the conv stopped before the slow backend.cancel."""
    mock_store = patch_store(mocker)
    backend_cancel_started = asyncio.Event()
    backend_cancel_may_finish = asyncio.Event()

    async def slow_backend_cancel(conv_id):
        backend_cancel_started.set()
        await backend_cancel_may_finish.wait()

    runner.backend.cancel = slow_backend_cancel
    runner._running["c1"] = mocker.MagicMock()

    async def _run():
        cancel_task = asyncio.create_task(runner.cancel("c1"))
        await backend_cancel_started.wait()
        cleared = mock_store.end_turn.called
        backend_cancel_may_finish.set()
        await cancel_task
        assert cleared, "needs_response still True while backend.cancel runs -> immediate resend would 409"

    asyncio.run(_run())


def test_a_resend_accepted_during_a_slow_cancel_is_run(runner, mocker, fake_redis):
    mocker.patch("web.runner.store").get_conversation.return_value = mocker.MagicMock(needs_response=True)
    backend_cancel_started = asyncio.Event()
    backend_cancel_may_finish = asyncio.Event()

    async def slow_backend_cancel(conv_id):
        backend_cancel_started.set()
        await backend_cancel_may_finish.wait()

    runner.backend.cancel = slow_backend_cancel
    run_agent = mocker.patch.object(runner, "_run_agent", new=mocker.AsyncMock())

    async def _run():
        old_run = runner._running["c1"] = asyncio.create_task(asyncio.sleep(10))
        cancel_task = asyncio.create_task(runner.cancel("c1"))
        await backend_cancel_started.wait()
        await runner.submit("c1", "renvoi", [])
        consumer = asyncio.create_task(runner._consumer_loop())
        try:
            async with asyncio.timeout(3):
                while not run_agent.called:
                    await asyncio.sleep(0.01)
        finally:
            backend_cancel_may_finish.set()
            await cancel_task
            consumer.cancel()
            old_run.cancel()
            await asyncio.gather(consumer, old_run, return_exceptions=True)

    asyncio.run(_run())

    assert run_agent.call_args.args[1] == "renvoi"


def test_cancel_all_backends_calls_get_agent_for_both_backends_when_fallback_configured(runner, mocker):
    mocker.patch("web.runner.config.AGENT_BACKEND", "cli")
    mocker.patch("web.runner.config.AGENT_FALLBACK_BACKEND", "cli-ollama")
    spy = mocker.patch("web.runner.get_agent", return_value=mocker.MagicMock(cancel=mocker.AsyncMock()))

    async def _run():
        await runner._cancel_all_backends("c1")

    asyncio.run(_run())

    assert {call.args[0] for call in spy.call_args_list} == {"cli", "cli-ollama"}


def test_submit_clears_stale_done_key_from_previous_cancel(runner, fake_redis, mocker):
    """submit() must clear the done marker a prior cancel left behind."""
    mock_store = patch_store(mocker)
    mock_store.last_user_message_id.return_value = 3

    async def _run():
        await runner.cancel("c1")
        assert await runner.is_done("c1", 3)  # stale marker left by cancel (TTL 600s)
        await runner.submit("c1", "nouvelle question", [])
        assert not await runner.is_done("c1", 3), "new run must not inherit the previous cancel's done marker"

    asyncio.run(_run())


def test_finishing_old_run_does_not_evict_a_restarted_run(mocker, fake_redis):
    """An old run finishing must not clobber a same-conv restart."""
    runner = make_runner(mocker, fake_redis)
    patch_store(mocker).last_user_message_id.return_value = 1

    old_can_finish = asyncio.Event()

    async def old_stream(**kwargs):
        await old_can_finish.wait()
        return
        yield  # noqa: F841

    async def new_stream(**kwargs):
        await asyncio.sleep(5)
        yield make_event("assistant", "x")

    async def _run():
        runner.backend.send_message = old_stream
        old_task = asyncio.create_task(runner._run_agent("c1", "old", None, None, make_turn("cli")))
        runner._running["c1"] = old_task
        await asyncio.sleep(0.05)

        await runner.cancel("c1")
        assert "c1" not in runner._running

        runner.backend.send_message = new_stream
        new_task = asyncio.create_task(runner._run_agent("c1", "new", None, None, make_turn("cli")))
        runner._running["c1"] = new_task
        await runner.cleanup("c1")
        await asyncio.sleep(0.05)
        assert runner._running.get("c1") is new_task

        old_can_finish.set()
        await asyncio.sleep(0.1)

        assert runner._running.get("c1") is new_task, "old run's finally evicted the restarted run"
        assert not await runner.is_done("c1", 1), "old run's finally marked the restarted run as done"

        new_task.cancel()
        old_task.cancel()
        await asyncio.gather(new_task, old_task, return_exceptions=True)

    asyncio.run(_run())


def test_cancelled_run_ending_late_leaves_a_resend_in_preparation_alone(mocker, fake_redis):
    """A cancelled run still uploading its session must not release the resend the consumer is preparing."""
    runner = make_runner(mocker, fake_redis)
    mock_store = patch_store(mocker)
    mock_store.last_user_message_id.return_value = 1
    old_can_finish = asyncio.Event()

    async def old_stream(**kwargs):
        await old_can_finish.wait()
        return
        yield  # noqa: F841

    async def _run():
        runner.backend.send_message = old_stream
        old_task = asyncio.create_task(runner._run_agent("c1", "old", None, None, make_turn("cli")))
        runner._running["c1"] = old_task
        await asyncio.sleep(0.05)

        await runner.cancel("c1")
        await runner.submit("c1", "nouvelle question", [])
        await fake_redis.set("autometa:running:c1", "worker-preparing-the-resend")
        mock_store.end_turn.reset_mock()

        old_can_finish.set()
        await asyncio.wait_for(old_task, 1)

        assert not await runner.is_done("c1", 1), "the late cancelled run closed the resend's stream"
        assert not mock_store.end_turn.called, "the late cancelled run cleared needs_response under the resend"
        assert await fake_redis.get("autometa:running:c1") == "worker-preparing-the-resend"

    asyncio.run(_run())


def test_run_agent_surfaces_backend_error_event(runner, mocker):
    """A backend 'error' event (CLI exit 1 on a dash prompt) must reach the user."""
    mock_store = patch_store(mocker)
    mock_msg = mocker.MagicMock()
    mock_msg.id = 1
    mock_store.add_message.return_value = mock_msg

    async def err_stream(**kwargs):
        yield make_event("error", "Process exited with code 1: error: unknown option '- foo'")

    runner.backend.send_message = err_stream

    async def _run():
        await runner._run_agent("c1", "- foo", None, None, make_turn("cli"))
        stored = [str(c.args) for c in mock_store.add_message.call_args_list]
        assert any("unknown option" in s for s in stored), "backend error event was dropped; user sees nothing"

    asyncio.run(_run())


def test_notify_publishes_update(runner, fake_redis):
    async def _run():
        pubsub = fake_redis.pubsub()
        await pubsub.subscribe("autometa:conv:c1")
        await pubsub.get_message()  # consume subscribe confirmation
        await runner.notify("c1")
        await asyncio.sleep(0.05)
        msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1)
        assert msg is not None and msg["data"] == "update"
        await pubsub.unsubscribe()

    asyncio.run(_run())


@pytest.mark.parametrize(
    ("stored", "asked", "done"), [(None, 5, False), ("4", 5, False), ("5", 5, True), ("6", 5, True)]
)
def test_is_done_only_for_the_asked_question_or_later(runner, fake_redis, stored, asked, done):
    async def _run():
        if stored is not None:
            await fake_redis.set("autometa:done:c1", stored)
        return await runner.is_done("c1", asked)

    assert asyncio.run(_run()) is done


def test_notify_done_publishes_the_question_it_closes(runner, fake_redis):
    async def _run():
        pubsub = fake_redis.pubsub()
        await pubsub.subscribe("autometa:conv:c1")
        await pubsub.get_message()
        await runner.notify_done("c1", 42)
        msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1)
        return msg["data"], await fake_redis.get("autometa:done:c1")

    assert asyncio.run(_run()) == ("done:42", "42")


def test_a_clean_turn_with_waiting_messages_queues_the_next_turn_without_closing_the_stream(mocker, fake_redis):
    runner = make_runner(mocker, fake_redis)
    mock_store = patch_store(mocker)
    mock_store.end_turn.return_value = [Message(id=7, content="q1"), Message(id=8, content="q2")]
    notify = mocker.patch.object(runner, "notify", new=mocker.AsyncMock())

    async def _run():
        task = asyncio.create_task(runner._run_agent("c1", "hi", "alice@example.com", None, make_turn("cli")))
        runner._running["c1"] = task
        await asyncio.wait_for(task, 1)
        return await fake_redis.lrange("autometa:tasks", 0, -1), await fake_redis.get("autometa:done:c1")

    tasks, done = asyncio.run(_run())

    mock_store.end_turn.assert_called_once_with("c1", flush=True)
    assert [(json.loads(t)["prompt"], json.loads(t)["user_email"]) for t in tasks] == [("q2", "alice@example.com")]
    assert done is None
    notify.assert_awaited_with("c1", "queue")


def test_the_turn_of_waiting_messages_is_queued_under_their_author_s_name_not_the_ending_turn_s(mocker, fake_redis):
    runner = make_runner(mocker, fake_redis)
    mock_store = patch_store(mocker)
    mock_store.end_turn.return_value = [Message(id=7, content="de Bob", author_email="bob@example.com")]
    mocker.patch.object(runner, "notify", new=mocker.AsyncMock())

    async def _run():
        task = asyncio.create_task(runner._run_agent("c1", "hi", "alice@example.com", None, make_turn("cli")))
        runner._running["c1"] = task
        await asyncio.wait_for(task, 1)
        return await fake_redis.lrange("autometa:tasks", 0, -1)

    tasks = asyncio.run(_run())

    assert [(json.loads(t)["prompt"], json.loads(t)["user_email"]) for t in tasks] == [("de Bob", "bob@example.com")]


def test_a_finished_turn_leaves_the_slot_before_clearing_needs_response(mocker, fake_redis):
    runner = make_runner(mocker, fake_redis)
    mock_store = patch_store(mocker)
    seen = {}

    def record(conv_id, flush):
        seen["slot_free"] = conv_id not in runner._running
        return []

    mock_store.end_turn.side_effect = record

    async def _run():
        task = asyncio.create_task(runner._run_agent("c1", "hi", None, None, make_turn("cli", question_id=9)))
        runner._running["c1"] = task
        await asyncio.wait_for(task, 1)
        return await fake_redis.get("autometa:done:c1")

    assert asyncio.run(_run()) == "9"
    assert seen == {"slot_free": True}


def test_cleanup_removes_done_key(runner, fake_redis):
    async def _run():
        await runner.notify_done("c1", 1)
        assert await runner.is_done("c1", 1)
        await runner.cleanup("c1")
        assert not await runner.is_done("c1", 1)

    asyncio.run(_run())


def test_subscribe_receives_messages(runner, fake_redis):
    async def _run():
        pubsub = await runner.subscribe("c1")
        await pubsub.get_message()  # consume subscribe confirmation
        await runner.notify("c1")
        await asyncio.sleep(0.05)
        msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1)
        assert msg is not None and msg["data"] == "update"
        await pubsub.unsubscribe()
        await pubsub.aclose()

    asyncio.run(_run())


def test_consumer_picks_task(mocker, fake_redis):
    runner = make_runner(mocker, fake_redis)
    mock_store = patch_store(mocker)
    mock_conv = mocker.MagicMock()
    mock_conv.needs_response = True
    mock_store.get_conversation.return_value = mock_conv

    async def slow_stream(*a, **kw):
        await asyncio.sleep(10)
        yield

    runner.backend.send_message = slow_stream

    async def _run():
        await fake_redis.rpush(
            "autometa:tasks",
            json.dumps({
                "conv_id": "c1",
                "prompt": "hello",
                "history": [],
                "session_id": None,
                "user_email": None,
            }),
        )
        consumer = asyncio.create_task(runner._consumer_loop())
        await asyncio.sleep(0.5)
        assert "c1" in runner._running
        consumer.cancel()
        for t in runner._running.values():
            t.cancel()
        await asyncio.gather(consumer, *runner._running.values(), return_exceptions=True)

    asyncio.run(_run())


def test_consumer_reads_legacy_sentry_trace_key_for_rolling_deploy(mocker, fake_redis):
    """In-flight Redis payloads queued before this PR use 'sentry_trace';
    the consumer must still extract them so traces aren't dropped during deploy."""
    runner = make_runner(mocker, fake_redis)
    mock_store = patch_store(mocker)
    mock_conv = mocker.MagicMock()
    mock_conv.needs_response = True
    mock_store.get_conversation.return_value = mock_conv

    captured = {}

    async def fake_run_agent(*args, **kwargs):
        captured["trace_headers"] = args[3]

    mocker.patch.object(runner, "_run_agent", side_effect=fake_run_agent)

    async def _run():
        await fake_redis.rpush(
            "autometa:tasks",
            json.dumps({
                "conv_id": "c1",
                "prompt": "hi",
                "history": [],
                "sentry_trace": {"sentry-trace": "abc-1"},
            }),
        )
        consumer = asyncio.create_task(runner._consumer_loop())
        await asyncio.sleep(0.3)
        consumer.cancel()
        await asyncio.gather(consumer, return_exceptions=True)

    asyncio.run(_run())
    assert captured["trace_headers"] == {"sentry-trace": "abc-1"}


def test_consumer_prefers_new_trace_headers_key_over_legacy(mocker, fake_redis):
    runner = make_runner(mocker, fake_redis)
    mock_store = patch_store(mocker)
    mock_conv = mocker.MagicMock()
    mock_conv.needs_response = True
    mock_store.get_conversation.return_value = mock_conv

    captured = {}

    async def fake_run_agent(*args, **kwargs):
        captured["trace_headers"] = args[3]

    mocker.patch.object(runner, "_run_agent", side_effect=fake_run_agent)

    async def _run():
        await fake_redis.rpush(
            "autometa:tasks",
            json.dumps({
                "conv_id": "c1",
                "prompt": "hi",
                "history": [],
                "trace_headers": {"sentry-trace": "new"},
                "sentry_trace": {"sentry-trace": "legacy"},
            }),
        )
        consumer = asyncio.create_task(runner._consumer_loop())
        await asyncio.sleep(0.3)
        consumer.cancel()
        await asyncio.gather(consumer, return_exceptions=True)

    asyncio.run(_run())
    assert captured["trace_headers"] == {"sentry-trace": "new"}


def test_consumer_skips_stale_task(mocker, fake_redis):
    runner = make_runner(mocker, fake_redis)
    mock_store = patch_store(mocker)
    mock_conv = mocker.MagicMock()
    mock_conv.needs_response = False
    mock_store.get_conversation.return_value = mock_conv

    async def _run():
        await fake_redis.rpush(
            "autometa:tasks",
            json.dumps({
                "conv_id": "stale",
                "prompt": "old",
                "history": [],
                "session_id": None,
                "user_email": None,
            }),
        )
        consumer = asyncio.create_task(runner._consumer_loop())
        await asyncio.sleep(0.5)
        assert "stale" not in runner._running
        assert await fake_redis.llen("autometa:tasks") == 0
        consumer.cancel()
        await asyncio.gather(consumer, return_exceptions=True)

    asyncio.run(_run())


def test_consumer_survives_task_handling_exception(mocker, fake_redis):
    """A transient error on one task must not kill the loop; it must keep serving the next task."""
    runner = make_runner(mocker, fake_redis)
    mock_store = patch_store(mocker)
    good_conv = mocker.MagicMock()
    good_conv.needs_response = True
    mock_store.get_conversation.side_effect = [RuntimeError("db connection lost"), good_conv]
    mock_store.get_engine_state.return_value = {"session_id": None, "seen_through": None}

    async def slow_stream(*a, **kw):
        await asyncio.sleep(10)
        yield

    runner.backend.send_message = slow_stream

    async def _run():
        for cid in ("boom", "good"):
            await fake_redis.rpush("autometa:tasks", json.dumps({"conv_id": cid, "prompt": "p", "history": []}))
        consumer = asyncio.create_task(runner._consumer_loop())
        await asyncio.sleep(1.0)
        assert "good" in runner._running, "consumer died on the first task's exception; the next task was never served"
        consumer.cancel()
        for t in runner._running.values():
            t.cancel()
        await asyncio.gather(consumer, *runner._running.values(), return_exceptions=True)

    asyncio.run(_run())


def test_consumer_survives_when_recovery_also_fails(mocker, fake_redis):
    """A sustained outage makes the recovery I/O fail too; the loop must still survive and serve the next task."""
    runner = make_runner(mocker, fake_redis)
    mock_store = patch_store(mocker)
    good_conv = mocker.MagicMock()
    good_conv.needs_response = True
    mock_store.get_conversation.side_effect = [RuntimeError("db down"), good_conv]
    mock_store.end_turn.side_effect = RuntimeError("db still down")
    mock_store.get_engine_state.return_value = {"session_id": None, "seen_through": None}

    async def slow_stream(*a, **kw):
        await asyncio.sleep(10)
        yield

    runner.backend.send_message = slow_stream

    async def _run():
        for cid in ("boom", "good"):
            await fake_redis.rpush("autometa:tasks", json.dumps({"conv_id": cid, "prompt": "p", "history": []}))
        consumer = asyncio.create_task(runner._consumer_loop())
        await asyncio.sleep(1.0)
        assert "good" in runner._running, "loop died when its own recovery I/O failed"
        consumer.cancel()
        for t in runner._running.values():
            t.cancel()
        await asyncio.gather(consumer, *runner._running.values(), return_exceptions=True)

    asyncio.run(_run())


def test_dod_1_consumer_keeps_retrying_when_redis_stops_answering(silent_redis, caplog):
    """Sur une file muette, chaque attente de la boucle lève au lieu de la figer, et la boucle recommence."""
    runner = TaskRunner()

    async def _run():
        consumer = asyncio.create_task(runner._consumer_loop())
        await asyncio.sleep(2)
        consumer.cancel()
        await asyncio.gather(consumer, return_exceptions=True)

    with caplog.at_level(logging.ERROR, logger="web.runner"):
        asyncio.run(_run())
    assert sum("consumer loop failed" in r.getMessage() for r in caplog.records) >= 2


@pytest.fixture
def refused_redis(mocker):
    """Redis dont le port refuse la connexion."""
    with socket.create_server(("127.0.0.1", 0)) as server:
        port = server.getsockname()[1]
    mocker.patch("web.config.REDIS_URL", f"redis://127.0.0.1:{port}/0")
    mocker.patch("web.redis_conn._pool", None)


@pytest.mark.parametrize("loop", ["_consumer_loop", "_heartbeat_loop", "_sweep_loop"])
def test_dod_4_background_loops_survive_starting_while_redis_is_down(refused_redis, loop):
    """Chaque boucle survit à une file injoignable dès sa première vérification de connexion."""

    async def _run():
        await get_redis()
        task = asyncio.create_task(getattr(TaskRunner(), loop)())
        await asyncio.sleep(1)
        alive = not task.done()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        return alive

    assert asyncio.run(_run())


def test_dod_4_startup_succeeds_while_redis_is_down_with_conversations_to_release(mocker, refused_redis):
    """Le démarrage aboutit quand la file est injoignable et que des conversations restent à débloquer."""
    mocker.patch("web.runner.get_agent")
    mocker.patch("web.runner.schema_ready", return_value=True)
    patch_store(mocker).get_running_conversation_ids.return_value = ["c1"]
    runner = TaskRunner()

    async def _run():
        await runner.startup()
        await asyncio.sleep(1)
        loops = [runner._consumer_task, runner._heartbeat_task, runner._sweep_task]
        alive = [not task.done() for task in loops]
        for task in loops:
            task.cancel()
        await asyncio.gather(*loops, return_exceptions=True)
        return alive

    assert asyncio.run(_run()) == [True, True, True]


def test_consumer_recovers_and_notifies_on_setup_failure(mocker, fake_redis):
    """A task erroring mid-setup is un-stuck (needs_response + running key), the user is told, the stream closes."""
    runner = make_runner(mocker, fake_redis)
    mock_store = patch_store(mocker)
    mock_store.last_user_message_id.return_value = 0
    conv = mocker.MagicMock()
    conv.needs_response = True
    mock_store.get_conversation.return_value = conv
    mocker.patch("web.runner.prepare_turn", side_effect=RuntimeError("s3 unreachable"))

    async def _run():
        await fake_redis.rpush(
            "autometa:tasks", json.dumps({"conv_id": "boom", "prompt": "p", "history": [], "session_id": "s1"})
        )
        consumer = asyncio.create_task(runner._consumer_loop())
        await asyncio.sleep(0.3)
        consumer.cancel()
        await asyncio.gather(consumer, return_exceptions=True)
        mock_store.end_turn.assert_any_call("boom", flush=False)
        assert not await fake_redis.exists("autometa:running:boom"), "running key left behind for the failed conv"
        assert any(
            c.args[0] == "boom" and c.args[1] == "assistant" and "erreur" in c.args[2].lower()
            for c in mock_store.add_message.call_args_list
        ), "no error message was shown to the user"
        assert await runner.is_done("boom", 0), "stream never closed; client waits forever"

    asyncio.run(_run())


def test_run_agent_notifies_and_cleans_up(runner, mocker, fake_redis):
    mock_store = patch_store(mocker)
    mock_msg = mocker.MagicMock()
    mock_msg.id = 42
    mock_store.add_message.return_value = mock_msg

    events = [make_event("assistant", "Hello")]

    async def mock_stream(*args, **kwargs):
        for e in events:
            yield e

    runner.backend.send_message = mock_stream

    async def _run():
        await runner._run_agent("c1", "prompt", None, None, make_turn("cli"))
        mock_store.end_turn.assert_called_with("c1", flush=False)
        assert await runner.is_done("c1", 1)

    asyncio.run(_run())


def test_run_agent_clears_needs_response_on_error(runner, mocker, fake_redis):
    mock_store = patch_store(mocker)

    async def mock_stream(*args, **kwargs):
        raise RuntimeError("boom")
        yield  # noqa: F841

    runner.backend.send_message = mock_stream

    async def _run():
        await runner._run_agent("c1", "prompt", None, None, make_turn("cli"))
        mock_store.end_turn.assert_called_with("c1", flush=False)
        assert await runner.is_done("c1", 1)

    asyncio.run(_run())


def test_startup_clears_stuck_conversations(runner, mocker, fake_redis):
    mock_store = patch_store(mocker)
    mocker.patch("web.runner.schema_ready", return_value=True)
    mock_store.get_running_conversation_ids.return_value = ["c1", "c2"]

    async def _run():
        await runner._recover_stuck(fake_redis)
        assert mock_store.add_message.call_count == 2

    asyncio.run(_run())


def test_startup_skips_recovery_on_unmigrated_db(runner, mocker, fake_redis):
    """Fresh review-app DB: the schema is created by postdeploy, which Scalingo runs only after the
    container has booted. Recovery must skip the missing table so boot succeeds instead of crashing."""
    mock_store = patch_store(mocker)
    mocker.patch("web.runner.schema_ready", return_value=False)

    async def _run():
        await runner._recover_stuck(fake_redis)

    asyncio.run(_run())
    mock_store.get_running_conversation_ids.assert_not_called()


def test_reconcile_clears_aged_stuck_conversations(mocker, fake_redis):
    """Periodic reconcile must query with the age threshold (race protection) and clear dead-worker convs."""
    runner = make_runner(mocker, fake_redis)
    mock_store = patch_store(mocker)
    mock_store.last_user_message_id.return_value = 0
    mock_store.get_running_conversation_ids.return_value = ["zombie"]

    async def _run():
        cleared = await runner._reconcile_stuck(fake_redis, min_age_seconds=300, note="*Interrompu.*")
        mock_store.get_running_conversation_ids.assert_called_once_with(older_than_seconds=300)
        mock_store.end_turn.assert_called_once_with("zombie", flush=False)
        mock_store.add_message.assert_called_once_with("zombie", "assistant", "*Interrompu.*")
        assert await runner.is_done("zombie", 0), "swept conv's SSE stream was never closed"
        assert cleared == 1

    asyncio.run(_run())


def test_reconcile_skips_conversation_with_live_worker(mocker, fake_redis):
    """A conversation genuinely running on a live worker must never be cleared by reconcile."""
    runner = make_runner(mocker, fake_redis)
    mock_store = patch_store(mocker)
    mock_store.get_running_conversation_ids.return_value = ["live"]

    async def _run():
        await fake_redis.set("autometa:running:live", "w1")
        await fake_redis.set("autometa:worker:w1", "1")
        cleared = await runner._reconcile_stuck(fake_redis, min_age_seconds=300, note="*x*")
        mock_store.end_turn.assert_not_called()
        assert cleared == 0

    asyncio.run(_run())


def test_reconcile_skips_queued_conversation(mocker, fake_redis):
    """A stuck conv whose task is still queued is waiting for a slot, not orphaned — keep it."""
    runner = make_runner(mocker, fake_redis)
    mock_store = patch_store(mocker)
    mock_store.get_running_conversation_ids.return_value = ["waiting"]

    async def _run():
        await fake_redis.rpush("autometa:tasks", json.dumps({"conv_id": "waiting", "prompt": "p", "history": []}))
        cleared = await runner._reconcile_stuck(fake_redis, min_age_seconds=900, note="*x*", skip_queued=True)
        mock_store.end_turn.assert_not_called()
        assert cleared == 0

    asyncio.run(_run())


def test_heartbeat_survives_redis_error(mocker, fake_redis):
    """A Redis blip must not kill the heartbeat — reconcile liveness and the sweep depend on it."""
    runner = make_runner(mocker, fake_redis)
    mocker.patch.object(fake_redis, "set", side_effect=RuntimeError("redis blip"))

    async def _run():
        hb = asyncio.create_task(runner._heartbeat_loop())
        await asyncio.sleep(0.2)
        assert not hb.done(), "heartbeat loop died on a Redis error"
        hb.cancel()
        await asyncio.gather(hb, return_exceptions=True)

    asyncio.run(_run())


def test_serialize_tool_use_with_category(mocker):
    mocker.patch("web.runner.classify_tool", return_value="API: Matomo")
    event = make_event("tool_use", {"tool": "Bash", "input": {"command": "curl ..."}})
    result = json.loads(_serialize_tool_event(event, "c1", None))
    assert result["category"] == "API: Matomo"


def test_serialize_tool_result_with_api_calls(mocker):
    mocker.patch("web.runner.parse_api_signals", return_value=[{"source": "matomo"}])
    event = make_event("tool_result", {"output": "some output with signals"})
    result = json.loads(_serialize_tool_event(event, "c1", None))
    assert "api_calls" in result


def test_serialize_tool_result_without_api_calls(mocker):
    mocker.patch("web.runner.parse_api_signals", return_value=[])
    event = make_event("tool_result", "plain text output")
    assert _serialize_tool_event(event, "c1", None) == "plain text output"


def _usage_raw_event(msg_id, model, usage):
    return {"message": {"id": msg_id, "model": model, "usage": usage}}


def test_record_usage_inserts_event(mocker):
    mock_store = patch_store(mocker)
    state = RunUsage()
    raw = _usage_raw_event(
        "msg_abc",
        "claude-sonnet-4-7",
        {
            "input_tokens": 100,
            "output_tokens": 50,
            "cache_creation_input_tokens": 200,
            "cache_read_input_tokens": 300,
            "service_tier": "priority",
        },
    )

    _record_usage("c1", raw, state, "cli")

    assert "msg_abc" in state.seen_ids
    assert state.output_total == 50
    assert state.last_model == "claude-sonnet-4-7"
    insert_kwargs = mock_store.insert_usage_event.call_args[1]
    assert insert_kwargs["conversation_id"] == "c1"
    assert insert_kwargs["cli_message_id"] == "msg_abc"
    assert insert_kwargs["model"] == "claude-sonnet-4-7"
    assert insert_kwargs["backend"] == "cli"
    assert insert_kwargs["usage"]["input_tokens"] == 100
    assert insert_kwargs["usage"]["output_tokens"] == 50


def test_record_usage_dedups_same_message_id(mocker):
    mock_store = patch_store(mocker)
    state = RunUsage()
    raw = _usage_raw_event("msg_dup", "claude-sonnet-4-7", {"input_tokens": 10, "output_tokens": 5})

    _record_usage("c1", raw, state, "cli")
    _record_usage("c1", raw, state, "cli")

    assert mock_store.insert_usage_event.call_count == 1
    assert state.output_total == 5


def test_record_usage_noop_when_usage_missing(mocker):
    mock_store = patch_store(mocker)
    state = RunUsage()

    _record_usage("c1", {"message": {"id": "msg_x", "model": "m"}}, state, "cli")

    assert mock_store.insert_usage_event.call_count == 0
    assert state.output_total == 0


def test_record_usage_leaves_state_unchanged_on_store_failure(mocker):
    mock_store = patch_store(mocker)
    mock_store.insert_usage_event.side_effect = RuntimeError("db is down")
    state = RunUsage()
    raw = _usage_raw_event("msg_boom", "claude-sonnet-4-7", {"input_tokens": 1, "output_tokens": 42})

    _record_usage("c1", raw, state, "cli")

    assert "msg_boom" in state.seen_ids
    assert state.output_total == 0
    assert state.last_model is None


def test_record_thinking_tail_writes_delta(mocker):
    mock_store = patch_store(mocker)
    state = RunUsage(output_total=141, last_model="claude-opus-4-7")

    _record_thinking_tail("c1", {"output_tokens": 1717, "service_tier": "standard"}, state, "cli")

    insert_kwargs = mock_store.insert_usage_event.call_args[1]
    assert insert_kwargs["kind"] == "thinking"
    assert insert_kwargs["model"] == "claude-opus-4-7"
    assert insert_kwargs["cli_message_id"] is None
    assert insert_kwargs["usage"]["output_tokens"] == 1576
    assert state.output_total == 1717


@pytest.mark.parametrize("total,recorded", [(50, 50), (50, 70), (0, 0)])
def test_record_thinking_tail_skips_when_no_delta(mocker, total, recorded):
    mock_store = patch_store(mocker)
    state = RunUsage(output_total=recorded, last_model="claude-sonnet-4-7")

    _record_thinking_tail("c1", {"output_tokens": total}, state, "cli")

    assert mock_store.insert_usage_event.call_count == 0


def test_record_thinking_tail_leaves_state_unchanged_on_store_failure(mocker):
    mock_store = patch_store(mocker)
    mock_store.insert_usage_event.side_effect = RuntimeError("db is down")
    state = RunUsage(output_total=10, last_model="claude-opus-4-7")

    _record_thinking_tail("c1", {"output_tokens": 1000}, state, "cli")

    assert state.output_total == 10


def test_record_span_usage_sets_gen_ai_attributes_on_active_span():
    from opentelemetry import trace
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    trace.set_tracer_provider(provider)
    tracer = trace.get_tracer("test")

    with tracer.start_as_current_span("agent.run"):
        _record_span_usage(
            {
                "input_tokens": 100,
                "output_tokens": 50,
                "cache_read_input_tokens": 30,
                "cache_creation_input_tokens": 10,
                "model": "claude-opus-4-7",
            },
        )

    span = exporter.get_finished_spans()[0]
    assert span.attributes["gen_ai.system"] == "anthropic"
    assert span.attributes["gen_ai.usage.input_tokens"] == 100
    assert span.attributes["gen_ai.usage.output_tokens"] == 50
    assert span.attributes["gen_ai.usage.cache_read_tokens"] == 30
    assert span.attributes["gen_ai.usage.cache_creation_tokens"] == 10
    assert span.attributes["gen_ai.request.model"] == "claude-opus-4-7"


def test_tool_span_is_current_between_tool_use_and_tool_result(mocker, fake_redis):
    """Sub-spans created during tool execution must inherit agent.tool as parent —
    proving the runner activates agent.tool via context.attach."""
    from opentelemetry import trace
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    trace.set_tracer_provider(provider)
    mocker.patch("web.runner.tracer", trace.get_tracer("web.runner"))
    patch_store(mocker)

    inner_tracer = trace.get_tracer("inner")
    inner_parent_ids: list[int] = []

    async def stream(**kwargs):
        yield make_event("tool_use", {"tool": "matomo"})
        with inner_tracer.start_as_current_span("inner_work") as inner:
            inner_parent_ids.append(inner.parent.span_id if inner.parent else 0)
        yield make_event("tool_result", {"output": "ok"})

    runner = make_runner(mocker, fake_redis)
    runner.backend.send_message = stream

    asyncio.run(runner._run_agent("c1", "p", None, None, make_turn("cli")))

    spans_by_name = {s.name: s for s in exporter.get_finished_spans()}
    tool_span_id = spans_by_name["agent.tool"].context.span_id
    assert inner_parent_ids == [tool_span_id], (
        "inner span should be parented by agent.tool — meaning agent.tool was current"
    )


def test_run_agent_tool_call_budget_exceeded(mocker, fake_redis):
    runner = make_runner(mocker, fake_redis)
    mocker.patch("web.runner.config.MAX_TOOL_CALLS", 3)
    mocker.patch("web.runner.config.TOOL_CALL_WARNING", 2)
    mock_store = patch_store(mocker)
    mock_msg = mocker.MagicMock()
    mock_msg.id = 1
    mock_store.add_message.return_value = mock_msg

    events = []
    for i in range(10):
        events.append(make_event("tool_use", {"tool": "Bash", "input": {"command": f"echo {i}"}}))
        events.append(make_event("tool_result", {"tool": "Bash", "output": f"result {i}"}))
    events.append(make_event("assistant", "Done"))

    async def mock_stream(*args, **kwargs):
        for e in events:
            yield e

    runner.backend.send_message = mock_stream

    async def _run():
        await runner._run_agent("c1", "prompt", None, None, make_turn("cli"))
        # The budget message should have been stored
        budget_calls = [
            call
            for call in mock_store.add_message.call_args_list
            if len(call.args) >= 3 and call.args[1] == "assistant" and "Budget" in str(call.args[2])
        ]
        assert len(budget_calls) == 1
        assert "200" not in budget_calls[0].args[2]  # should use the mocked value 3
        assert "3" in budget_calls[0].args[2]

    asyncio.run(_run())


def test_run_agent_no_budget_when_disabled(mocker, fake_redis):
    runner = make_runner(mocker, fake_redis)
    mocker.patch("web.runner.config.MAX_TOOL_CALLS", 0)
    mocker.patch("web.runner.config.TOOL_CALL_WARNING", 0)
    mock_store = patch_store(mocker)
    mock_msg = mocker.MagicMock()
    mock_msg.id = 1
    mock_store.add_message.return_value = mock_msg

    events = [
        make_event("tool_use", {"tool": "Bash", "input": {"command": "echo 1"}}),
        make_event("tool_result", {"tool": "Bash", "output": "1"}),
        make_event("assistant", "Done"),
    ]

    async def mock_stream(*args, **kwargs):
        for e in events:
            yield e

    runner.backend.send_message = mock_stream

    async def _run():
        await runner._run_agent("c1", "prompt", None, None, make_turn("cli"))
        budget_calls = [
            call
            for call in mock_store.add_message.call_args_list
            if len(call.args) >= 3 and "Budget" in str(call.args[2])
        ]
        assert len(budget_calls) == 0

    asyncio.run(_run())


def test_persist_failure_delegates_to_record_failure(mocker):
    record = mocker.patch("web.runner.record_failure")

    _persist_failure("conv-1", "Ma conversation", "désolé", "boom", "http://x/explorations/conv-1", "user-9")

    record.assert_called_once_with(
        "conv-1", "Ma conversation", "désolé", "boom", "http://x/explorations/conv-1", "user-9"
    )


def test_check_failure_spawns_persist_thread_with_conversation_context(mocker):
    conv = mocker.MagicMock(title="Ma conversation", user_id="user-9")
    mocker.patch("web.runner.store.get_conversation", return_value=conv)
    thread = mocker.patch("web.runner.threading.Thread")

    _check_failure("conv-1", "Je suis désolé, une erreur.")

    assert thread.call_args.kwargs["target"] is _persist_failure
    conv_id, title, marker, snippet, url, user_id = thread.call_args.kwargs["args"]
    assert (conv_id, title, marker, user_id) == ("conv-1", "Ma conversation", "désolé", "user-9")
    assert "désolé" in snippet.lower()
    assert url.endswith("/explorations/conv-1")
    thread.return_value.start.assert_called_once()


def test_check_failure_ignores_text_without_marker(mocker):
    thread = mocker.patch("web.runner.threading.Thread")

    _check_failure("conv-1", "Voici le résultat de votre analyse.")

    thread.assert_not_called()


def test_persist_failure_swallows_db_errors(mocker, caplog):
    mocker.patch("web.runner.record_failure", side_effect=SQLAlchemyError("down"))

    _persist_failure("conv-1", "Ma conversation", "désolé", "boom", "http://x", None)

    assert "conv-1" in caplog.text


def test_run_agent_emits_completion_log(runner, mocker, caplog):
    import logging

    patch_store(mocker)

    with caplog.at_level(logging.INFO, logger="web.runner"):
        asyncio.run(runner._run_agent("c1", "prompt", None, None, make_turn("cli")))

    matches = [r for r in caplog.records if r.message == "agent.run.completed"]
    assert len(matches) == 1
    record = matches[0]
    assert getattr(record, "session.id") == "c1"
    assert getattr(record, "agent.tool_calls") == 0
    assert getattr(record, "agent.status") == "ok"
    assert isinstance(getattr(record, "agent.duration"), float)


def test_run_agent_emits_tool_completion_log(runner, mocker, caplog):
    import logging

    async def tool_stream(**kwargs):
        yield make_event("tool_use", {"tool": "bash"})
        yield make_event("tool_result", {"result": "ok"})

    runner.backend.send_message = tool_stream
    patch_store(mocker)

    with caplog.at_level(logging.INFO, logger="web.runner"):
        asyncio.run(runner._run_agent("c1", "prompt", None, None, make_turn("cli")))

    tool_logs = [r for r in caplog.records if r.message == "agent.tool.completed"]
    assert len(tool_logs) == 1
    record = tool_logs[0]
    assert getattr(record, "tool.name") == "bash"
    assert getattr(record, "session.id") == "c1"
    assert isinstance(getattr(record, "tool.duration"), float)

    run_logs = [r for r in caplog.records if r.message == "agent.run.completed"]
    assert len(run_logs) == 1
    assert getattr(run_logs[0], "agent.tool_calls") == 1


def test_run_agent_emits_error_status_on_exception(runner, mocker, caplog):
    import logging

    async def failing_stream(**kwargs):
        raise RuntimeError("boom")
        yield  # noqa: F841

    runner.backend.send_message = failing_stream
    patch_store(mocker)

    with caplog.at_level(logging.INFO, logger="web.runner"):
        asyncio.run(runner._run_agent("c1", "prompt", None, None, make_turn("cli")))

    matches = [r for r in caplog.records if r.message == "agent.run.completed"]
    assert len(matches) == 1
    assert getattr(matches[0], "agent.status") == "error"


def _complex_messages(n=41):
    return [Message(type="user", content="q") for _ in range(n)]


def test_maybe_alert_complexity_injects_once_when_complex(runner, mocker):
    mock_store = patch_store(mocker)
    conv = mocker.MagicMock()
    conv.messages = _complex_messages()
    mock_store.get_conversation.return_value = conv

    asyncio.run(runner._maybe_alert_complexity("c1"))

    mock_store.add_message.assert_called_once_with("c1", "assistant", complexity.ALERT_MESSAGE)


def test_maybe_alert_complexity_skips_when_already_alerted(runner, mocker):
    mock_store = patch_store(mocker)
    conv = mocker.MagicMock()
    conv.messages = _complex_messages() + [Message(type="assistant", content=complexity.ALERT_MESSAGE)]
    mock_store.get_conversation.return_value = conv

    asyncio.run(runner._maybe_alert_complexity("c1"))

    mock_store.add_message.assert_not_called()


def test_maybe_alert_complexity_skips_when_simple(runner, mocker):
    mock_store = patch_store(mocker)
    conv = mocker.MagicMock()
    conv.messages = [Message(type="user", content="q")]
    mock_store.get_conversation.return_value = conv

    asyncio.run(runner._maybe_alert_complexity("c1"))

    mock_store.add_message.assert_not_called()


def test_maybe_alert_complexity_swallows_errors(runner, mocker):
    """A failure in the best-effort alert must not propagate and taint a successful turn."""
    mock_store = patch_store(mocker)
    mock_store.get_conversation.side_effect = RuntimeError("db blip")

    asyncio.run(runner._maybe_alert_complexity("c1"))

    mock_store.add_message.assert_not_called()


def test_alert_usage_limit_once_fires_a_single_slack_message(runner, mocker):
    notify = mocker.patch("web.runner.notify_alert_channel")
    reset = "2026-07-20T17:00:00+00:00"

    async def _run():
        await runner._alert_usage_limit_once(reset)
        await runner._alert_usage_limit_once(reset)  # same window → eaten
        await runner._alert_usage_limit_once("2026-07-21T09:00:00+00:00")  # new window → alerts

    asyncio.run(_run())
    assert notify.call_count == 2
    assert "heure de Paris" in notify.call_args_list[0].args[0]


def test_alert_usage_limit_once_ignores_missing_reset(runner, mocker):
    notify = mocker.patch("web.runner.notify_alert_channel")

    asyncio.run(runner._alert_usage_limit_once(None))

    notify.assert_not_called()


def test_alert_usage_limit_survives_slack_failure(runner, mocker, caplog):
    mocker.patch("web.runner.notify_alert_channel", side_effect=RuntimeError("slack down"))

    with caplog.at_level(logging.ERROR, logger="web.runner"):
        asyncio.run(runner._alert_usage_limit_once("2026-07-20T17:00:00+00:00"))

    # Best-effort: the failure is swallowed (no raise) but logged so it isn't silent.
    assert any("usage-limit Slack alert failed" in r.message for r in caplog.records)


def test_run_agent_limit_event_stores_verbatim_and_alerts(runner, mocker, fake_redis):
    mock_store = patch_store(mocker)
    mock_store.add_message.return_value = mocker.MagicMock(id=1)
    alert = mocker.patch.object(runner, "_alert_usage_limit_once", mocker.AsyncMock())

    events = [
        AgentMessage(
            type="limit",
            content="Vous avez atteint la limite d'utilisation du modèle Claude.",
            raw={"reset": "2026-07-20T17:00:00+00:00"},
        )
    ]

    async def mock_stream(*args, **kwargs):
        for e in events:
            yield e

    runner.backend.send_message = mock_stream

    asyncio.run(runner._run_agent("c1", "prompt", None, None, make_turn("cli")))

    stored = [c.args for c in mock_store.add_message.call_args_list if c.args[1] == "limit"]
    assert stored == [("c1", "limit", "Vous avez atteint la limite d'utilisation du modèle Claude.")]
    # Not stored as a generic assistant/error message — it renders as its own callout.
    assert not any(a[1] == "assistant" for a in mock_store.add_message.call_args_list)
    alert.assert_awaited_once_with("2026-07-20T17:00:00+00:00")


def test_a_redis_failure_at_turn_end_still_clears_needs_response(mocker, fake_redis):
    runner = make_runner(mocker, fake_redis)
    mock_store = patch_store(mocker)
    mocker.patch.object(fake_redis, "delete", side_effect=ConnectionError("redis down"))

    async def _run():
        task = asyncio.create_task(runner._run_agent("c1", "hi", None, None, make_turn("cli")))
        runner._running["c1"] = task
        await asyncio.wait_for(task, 1)

    asyncio.run(_run())

    mock_store.end_turn.assert_called_once_with("c1", flush=False)


def test_cancel_closes_the_question_that_was_running(runner, fake_redis, mocker):
    mock_store = patch_store(mocker)
    latest = {"question": 5}
    mock_store.last_user_message_id.side_effect = lambda conv_id: latest["question"]
    mock_store.end_turn.side_effect = lambda conv_id, flush: latest.update(question=9) or []

    async def _run():
        await runner.cancel("c1")
        return await fake_redis.get("autometa:done:c1")

    assert asyncio.run(_run()) == "5"
