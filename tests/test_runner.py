"""Tests for web/runner.py — the TaskRunner plays the turns the store hands out."""

import asyncio
import json
import logging
import socket

import fakeredis.aioredis
import pytest
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy.exc import SQLAlchemyError

from web import complexity
from web.agents.base import AgentMessage
from web.agents.cli import CLIBackend
from web.database import Message
from web.runner import (
    EngineTurn,
    Running,
    RunUsage,
    StreamEnd,
    TaskRunner,
    _check_failure,
    _persist_failure,
    _record_span_usage,
    _record_thinking_tail,
    _record_usage,
    _serialize_tool_event,
    is_limited,
    turn_outcome,
)
from web.stores.turns import BUDGET, CLEAN, EMPTY, FAILED, LIMIT, LOST, MEMORY, SHUTDOWN, STOPPED, Closed, Turn

LIMIT_RESET = "2099-01-01T00:00:00+00:00"


@pytest.fixture
def fake_redis():
    return fakeredis.aioredis.FakeRedis(decode_responses=True)


@pytest.fixture(autouse=True)
def _no_fallback_backend(mocker):
    # Why: _run_turn rejoue le tour sur le moteur de secours ; ces tests supposent une passe unique
    # et ne doivent pas dépendre d'un AGENT_FALLBACK_BACKEND exporté dans l'environnement.
    mocker.patch("web.runner.config.AGENT_FALLBACK_BACKEND", "")


def patch_store(mocker):
    """Le store du runner : aucun tour à prendre ni perdu, et une clôture qui ne chaîne rien."""
    store = mocker.patch("web.runner.store")
    store.close_turn.return_value = Closed(4)
    store.take_turn.return_value = None
    store.beat.side_effect = set
    store.lost_turns.return_value = []
    store.get_conversation.return_value = None
    return store


def make_runner(mocker, redis, max_concurrent=2):
    mock_backend = mocker.MagicMock()
    mock_backend.send_message = stream_of()
    mock_backend.cancel = mocker.AsyncMock()
    mocker.patch("web.runner.get_agent", return_value=mock_backend)
    if redis is not None:
        mocker.patch("web.runner.get_redis", return_value=redis)
    mocker.patch("web.runner.config.MAX_CONCURRENT_AGENTS", max_concurrent)
    mocker.patch("web.runner.memory_introspect.container_pressure", return_value=None)
    mocker.patch("web.runner.session_sync")
    mocker.patch("web.runner.prepare_turn", return_value=make_engine_turn())
    mocker.patch("web.runner.uploads")
    mocker.patch("web.runner.notify_alert_channel")
    r = TaskRunner()
    # Why: get_agent above resolves every engine name to this one mock, so tests reach it here.
    r.backend = mock_backend
    return r


def make_engine_turn(backend="cli", session_id="s1", history=None, question_id=1):
    return EngineTurn(backend, session_id, history or [], question_id)


def make_running(conv_id="c1", turn_id=4, question_id=9, prompt="prompt", user=None, trace_headers=None):
    return Running(Turn(turn_id, conv_id, question_id, prompt, user, trace_headers=trace_headers))


def make_event(type, content, raw=None):
    return AgentMessage(type=type, content=content, raw=raw or {})


def limit_event():
    return make_event("limit", "Limite d'utilisation atteinte.", {"reset": LIMIT_RESET})


def stream_of(*events):
    """Un flux de moteur qui rend ces événements, et lève ceux qui sont des exceptions."""

    async def stream(*args, **kwargs):
        for event in events:
            if isinstance(event, Exception):
                raise event
            yield event

    return stream


def handing_out(*turns):
    """Un `take_turn` qui rend ces tours l'un après l'autre (ou lève ceux qui sont des exceptions), puis rien."""
    left = list(turns)

    def take_turn(worker, busy):
        turn = left.pop(0) if left else None
        if isinstance(turn, Exception):
            raise turn
        return turn

    return take_turn


def play(runner, running=None):
    """Joue un tour jusqu'à sa clôture, inscrit comme le consommateur l'inscrit."""
    running = running or make_running()
    runner._running[running.turn.id] = running
    asyncio.run(runner._run_turn(running))
    return running


def patch_signals(mocker, runner):
    """Les signaux envoyés aux pages : (notify, notify_done)."""
    return (
        mocker.patch.object(runner, "notify", new=mocker.AsyncMock()),
        mocker.patch.object(runner, "notify_done", new=mocker.AsyncMock()),
    )


async def until(condition, timeout=3):
    async with asyncio.timeout(timeout):
        while not condition():
            await asyncio.sleep(0.01)


async def listening_to_revocations(redis):
    """Attend, 3 s au plus, qu'une boucle de révocation soit abonnée à son canal."""
    async with asyncio.timeout(3):
        while (await redis.pubsub_numsub("autometa:revoked"))[0][1] == 0:
            await asyncio.sleep(0.01)


async def stop(*tasks):
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


async def never_ends(*args, **kwargs):
    await asyncio.sleep(60)


@pytest.fixture
def runner(mocker, fake_redis):
    return make_runner(mocker, fake_redis)


@pytest.fixture
def refused_redis(mocker):
    """Redis dont le port refuse la connexion."""
    with socket.create_server(("127.0.0.1", 0)) as server:
        port = server.getsockname()[1]
    mocker.patch("web.config.REDIS_URL", f"redis://127.0.0.1:{port}/0")
    mocker.patch("web.redis_conn._pool", None)


@pytest.mark.parametrize("accepted", [True, False])
def test_submit_hands_the_prompt_to_the_store_and_says_whether_the_turn_took_it(runner, mocker, accepted):
    mock_store = patch_store(mocker)
    mock_store.submit_turn.return_value = accepted
    mocker.patch("web.runner.inject_trace_headers", return_value={"traceparent": "t1"})

    assert asyncio.run(runner.submit("c1", 3, "bonjour")) is accepted

    mock_store.submit_turn.assert_called_once_with("c1", 3, "bonjour", {"traceparent": "t1"})


def test_submit_clears_stale_done_key_from_previous_cancel(runner, mocker):
    """submit() must clear the done marker a prior cancel left behind."""
    mock_store = patch_store(mocker)
    mock_store.last_user_message_id.return_value = 3

    async def _run():
        await runner.cancel("c1")
        assert await runner.is_done("c1", 3)
        await runner.submit("c1", 4, "nouvelle question")
        assert not await runner.is_done("c1", 3), "new run must not inherit the previous cancel's done marker"

    asyncio.run(_run())


def test_submit_hands_the_prompt_to_the_store_while_redis_is_down(runner, mocker):
    mock_store = patch_store(mocker)
    mock_store.submit_turn.return_value = True
    mocker.patch("web.runner.get_redis", side_effect=RedisConnectionError("down"))

    assert asyncio.run(runner.submit("c1", 3, "bonjour")) is True


def test_consumer_takes_a_turn_and_runs_it(runner, mocker):
    mock_store = patch_store(mocker)
    turn = make_running().turn
    mock_store.take_turn.side_effect = handing_out(turn)
    run_turn = mocker.patch.object(runner, "_run_turn", new=mocker.AsyncMock())

    async def _run():
        consumer = asyncio.create_task(runner._consumer_loop())
        await until(lambda: run_turn.called)
        await stop(consumer)

    asyncio.run(_run())

    assert run_turn.call_args.args[0].turn is turn
    assert runner._running[turn.id].turn is turn
    assert mock_store.take_turn.call_args_list[0].args == (runner._worker_id, [])


def test_consumer_takes_no_more_turns_than_max_concurrent_agents(mocker, fake_redis):
    runner = make_runner(mocker, fake_redis, max_concurrent=1)
    mock_store = patch_store(mocker)
    mock_store.take_turn.side_effect = handing_out(make_running("c1", 1).turn, make_running("c2", 2).turn)
    mocker.patch.object(runner, "_run_turn", new=never_ends)

    async def _run():
        consumer = asyncio.create_task(runner._consumer_loop())
        await until(lambda: 1 in runner._running)
        await asyncio.sleep(0.7)
        while_full = mock_store.take_turn.call_count
        runner._running.pop(1)
        runner.wake()
        await until(lambda: 2 in runner._running)
        await stop(consumer, *(running.task for running in runner._running.values()))
        return while_full

    assert asyncio.run(_run()) == 1


def patch_memory(mocker, used, limit=4096):
    """La mémoire du conteneur, en Mio."""
    return mocker.patch(
        "web.runner.memory_introspect.container_pressure", return_value=(used * 1024**2, limit * 1024**2)
    )


def consume(mocker, runner, scenario):
    """Fait tourner le consommateur, avec des tours sans fin, le temps que `scenario` se déroule."""
    mocker.patch.object(runner, "_run_turn", new=never_ends)

    async def _run():
        consumer = asyncio.create_task(runner._consumer_loop())
        await scenario()
        await stop(consumer, *(running.task for running in runner._running.values() if running.task))

    asyncio.run(_run())


@pytest.mark.parametrize(("limit", "started"), [(1024, 1), (2048, 4), (4096, 7), (16384, 12)])
def test_turns_sent_together_count_for_the_memory_they_are_about_to_take(mocker, fake_redis, limit, started):
    runner = make_runner(mocker, fake_redis, max_concurrent=12)
    patch_memory(mocker, used=220, limit=limit)
    patch_store(mocker).take_turn.side_effect = handing_out(*(make_running(f"c{n}", n).turn for n in range(20)))

    async def scenario():
        await until(lambda: len(runner._running) >= started)
        await asyncio.sleep(0.1)

    consume(mocker, runner, scenario)

    assert len(runner._running) == started


def patch_agents(mocker, sizes):
    """La mémoire de l'agent de chaque conversation, en Mio."""
    backend = mocker.MagicMock(spec=CLIBackend)
    backend.agent_pids.return_value = {conv_id: pid for pid, conv_id in enumerate(sizes, 1)}
    mocker.patch("web.runner.get_agent", return_value=backend)
    memory = [size * 1024**2 for size in sizes.values()]
    mocker.patch("web.memory_guard.process_id", return_value=None)
    mocker.patch("web.memory_guard.process_tree.tree_memory", side_effect=lambda pid: memory[pid - 1])


@pytest.mark.parametrize(
    ("playing", "size", "room"),
    [
        # Six agents légers : 220 + 6 × 380 = 2 500 Mio s'ils grossissent ensemble, sous les 70 % (2 867).
        (6, 230, True),
        (6, 380, True),
        # Sept : 2 880 Mio, même si la mémoire lue n'en est qu'à 1 830.
        (7, 230, False),
        (7, 380, False),
        (11, 230, False),
    ],
)
def test_a_playing_turn_keeps_the_memory_its_agent_has_not_taken_yet(mocker, fake_redis, playing, size, room):
    runner = make_runner(mocker, fake_redis, max_concurrent=12)
    patch_memory(mocker, used=220 + playing * size)
    patch_agents(mocker, {f"c{n}": size for n in range(playing)})
    runner._running = {n: make_running(f"c{n}", n) for n in range(playing)}

    assert runner.has_room() is room


@pytest.mark.parametrize("gone", [0, 1], ids=["tous-installés", "un-sans-processus"])
def test_a_turn_whose_engine_has_no_process_counts_for_a_whole_agent(mocker, fake_redis, gone):
    # Why: ainsi en est-il d'un tour en préparation, du passage au moteur de secours et d'un CLI relancé.
    runner = make_runner(mocker, fake_redis, max_concurrent=12)
    patch_memory(mocker, used=2600 - gone * 380)
    patch_agents(mocker, {f"c{n}": 380 for n in range(gone, 5)})
    runner._running = {n: make_running(f"c{n}", n) for n in range(5)}

    assert runner.has_room()
    patch_memory(mocker, used=2900 - gone * 380)
    assert not runner.has_room()


@pytest.mark.parametrize(
    ("limit", "playing", "used", "room"),
    # Sans les 420 Mio du masquage : 2 Gio, 1 120 + 230 sous 1 741 ; 4 Gio, cinq agents à 380, 2 700 + 380 sous 3 481.
    [(2048, 3, 1540, True), (2048, 3, 1940, False), (4096, 5, 3120, True), (4096, 5, 3400, False)],
)
def test_an_idle_masking_process_makes_no_turn_wait(mocker, fake_redis, limit, playing, used, room):
    runner = make_runner(mocker, fake_redis, max_concurrent=12)
    patch_memory(mocker, used=used, limit=limit)
    patch_agents(mocker, {f"c{n}": 380 for n in range(playing)})
    mocker.patch("web.memory_guard.masking", return_value=(44, 420 * 1024**2))
    runner._running = {n: make_running(f"c{n}", n) for n in range(playing)}

    assert runner.has_room() is room


def test_an_agent_heavier_than_expected_frees_nothing_for_the_others(mocker, fake_redis):
    runner = make_runner(mocker, fake_redis, max_concurrent=12)
    patch_memory(mocker, used=220 + 1200 + 4 * 100)
    patch_agents(mocker, {"c0": 1200} | {f"c{n}": 100 for n in range(1, 5)})
    runner._running = {n: make_running(f"c{n}", n) for n in range(5)}

    assert not runner.has_room()


@pytest.mark.parametrize("web", [220, 221, 300, 600])
def test_on_2_gib_four_turns_start_at_once_whatever_the_web_process_takes(mocker, fake_redis, web):
    runner = make_runner(mocker, fake_redis, max_concurrent=12)
    patch_memory(mocker, used=web, limit=2048)
    patch_store(mocker).take_turn.side_effect = handing_out(*(make_running(f"c{n}", n).turn for n in range(20)))

    async def scenario():
        await until(lambda: len(runner._running) >= 4)
        await asyncio.sleep(0.1)

    consume(mocker, runner, scenario)

    assert len(runner._running) == 4


@pytest.mark.parametrize(
    ("limit", "used", "room"),
    # 85 % de 2 Gio : 1 740 Mio ; de 4 Gio : 3 481.
    [(2048, 1500, True), (2048, 1520, False), (4096, 3240, True), (4096, 3460, False)],
)
def test_below_four_a_turn_waits_when_its_start_would_get_another_one_killed(mocker, fake_redis, limit, used, room):
    runner = make_runner(mocker, fake_redis, max_concurrent=12)
    patch_memory(mocker, used=used, limit=limit)
    runner._running = {n: make_running(f"c{n}", n) for n in range(3)}

    assert runner.has_room() is room


def test_turns_wait_for_memory_then_start_by_themselves(mocker, fake_redis):
    runner = make_runner(mocker, fake_redis, max_concurrent=12)
    pressure = patch_memory(mocker, used=2900)
    take_turn = patch_store(mocker).take_turn
    take_turn.side_effect = handing_out(*(make_running(f"c{n}", n).turn for n in (1, 2)))
    runner._running = {n: make_running(f"c{n}", n) for n in range(3, 8)}

    async def scenario():
        await until(lambda: pressure.call_count > 1)
        take_turn.assert_not_called()
        patch_memory(mocker, used=220)
        await until(lambda: {1, 2} <= set(runner._running))

    consume(mocker, runner, scenario)

    assert {1, 2} <= set(runner._running)


def test_a_turn_starts_under_memory_pressure_when_none_is_playing(mocker, fake_redis):
    runner = make_runner(mocker, fake_redis, max_concurrent=12)
    patch_memory(mocker, used=4000)
    patch_store(mocker).take_turn.side_effect = handing_out(*(make_running(f"c{n}", n).turn for n in (1, 2)))

    async def scenario():
        await until(lambda: runner._running)
        await asyncio.sleep(0.1)
        assert list(runner._running) == [1]
        runner._running.pop(1).task.cancel()
        runner.wake()
        await until(lambda: runner._running)

    consume(mocker, runner, scenario)

    assert list(runner._running) == [2]


def test_without_a_memory_limit_the_ceiling_alone_applies(mocker, fake_redis):
    runner = make_runner(mocker, fake_redis, max_concurrent=12)
    runner._running = {n: make_running(f"c{n}", n) for n in range(11)}

    assert runner.has_room()
    runner._running[11] = make_running("c11", 11)
    assert not runner.has_room()


def test_consumer_tells_the_store_which_conversations_it_is_already_running(runner, mocker):
    mock_store = patch_store(mocker)
    runner._running[7] = make_running("c-busy", 7)

    async def _run():
        consumer = asyncio.create_task(runner._consumer_loop())
        await until(lambda: mock_store.take_turn.called)
        await stop(consumer)

    asyncio.run(_run())

    assert mock_store.take_turn.call_args.args == (runner._worker_id, ["c-busy"])


def test_consumer_survives_an_exception_from_the_store(runner, mocker, caplog):
    """A transient store error must not kill the loop; it must keep serving the next turn."""
    mock_store = patch_store(mocker)
    mock_store.take_turn.side_effect = handing_out(RuntimeError("db connection lost"), make_running().turn)
    mocker.patch.object(runner, "_run_turn", new=never_ends)

    async def _run():
        consumer = asyncio.create_task(runner._consumer_loop())
        await until(lambda: 4 in runner._running)
        await stop(consumer, runner._running[4].task)

    with caplog.at_level(logging.ERROR, logger="web.runner"):
        asyncio.run(_run())

    assert any("consumer loop failed" in r.getMessage() for r in caplog.records)


def test_startup_plays_a_turn_to_its_close_while_redis_is_down(mocker, refused_redis):
    runner = make_runner(mocker, None)
    mocker.patch("web.runner.schema_ready", return_value=True)
    mock_store = patch_store(mocker)
    runner.backend.send_message = stream_of(make_event("assistant", "Bonjour"))
    mock_store.take_turn.side_effect = handing_out(make_running().turn)

    async def _run():
        await runner.startup()
        await until(lambda: mock_store.close_turn.called, timeout=10)
        await runner.shutdown()

    asyncio.run(_run())

    mock_store.close_turn.assert_called_once_with("c1", CLEAN, 4, None)


@pytest.mark.parametrize("schema", [{"return_value": False}, {"side_effect": SQLAlchemyError("db unreachable")}])
def test_startup_takes_no_turn_until_the_schema_is_migrated(runner, mocker, schema):
    """Fresh review-app DB: the schema is created by postdeploy, after the container has booted."""
    mocker.patch("web.runner.schema_ready", **schema)
    mock_store = patch_store(mocker)

    async def _run():
        await runner.startup()
        await asyncio.sleep(0.2)
        waiting = not runner._serving.done()
        await runner.shutdown()
        return waiting

    assert asyncio.run(_run())
    mock_store.take_turn.assert_not_called()
    mock_store.lost_turns.assert_not_called()


def test_the_memory_guard_runs_from_startup_to_shutdown(runner, mocker):
    mocker.patch("web.runner.schema_ready", return_value=False)
    mocker.patch("web.config.MEMORY_GUARD_INTERVAL", 0.01)
    check = mocker.patch("web.memory_guard.check")

    async def _run():
        await runner.startup()
        await until(lambda: check.called)
        await runner.shutdown()
        await asyncio.sleep(0.05)
        calls = check.call_count
        await asyncio.sleep(0.05)
        return check.call_count - calls

    assert asyncio.run(_run()) == 0


def test_run_turn_gives_the_engine_the_prompt_and_identity_of_its_turn(runner, mocker):
    captured = {}

    async def capturing_stream(**kwargs):
        captured.update(kwargs)
        return
        yield

    runner.backend.send_message = capturing_stream
    mocker.patch("web.runner.prepare_turn", return_value=make_engine_turn("cli", "sess-engine", [{"role": "user"}]))
    patch_store(mocker)

    play(runner, make_running(prompt="combien ?", user="alice@example.com"))

    assert captured == {
        "conversation_id": "c1",
        "message": "combien ?",
        "history": [{"role": "user"}],
        "session_id": "sess-engine",
        "user_email": "alice@example.com",
        "model": None,
    }


def test_run_turn_continues_the_trace_of_the_request_that_submitted_it(runner, mocker):
    extract = mocker.patch("web.runner.extract_trace_context", return_value=None)
    patch_store(mocker)

    play(runner, make_running(trace_headers={"sentry-trace": "abc-1"}))

    extract.assert_called_once_with({"sentry-trace": "abc-1"})


def test_run_turn_prepares_the_turn_for_the_picked_backend_and_runs_it_there(runner, mocker):
    """The turn (session, catch-up) must be built for the backend pick_backend chose, then run as is."""
    mocker.patch("web.runner.pick_backend", return_value="cli-ollama")
    prepare = mocker.patch("web.runner.prepare_turn", return_value=make_engine_turn("cli-ollama"))
    get_agent = mocker.patch("web.runner.get_agent", return_value=runner.backend)
    patch_store(mocker)

    play(runner)

    prepare.assert_called_once_with("c1", "cli-ollama", 9)
    assert [call.args[0] for call in get_agent.call_args_list] == ["cli-ollama"]


def test_run_turn_restores_the_attachments_before_the_engine_runs(runner, mocker):
    order = []
    uploads = mocker.patch("web.runner.uploads")
    uploads.restore_conversation_files.side_effect = lambda conv_id: order.append(("restore", conv_id))
    mocker.patch("web.runner.get_agent", side_effect=lambda name: order.append(("engine", name)) or runner.backend)
    patch_store(mocker)

    play(runner)

    assert order[:2] == [("restore", "c1"), ("engine", "cli")]


@pytest.mark.parametrize(
    ("events", "outcome", "note"),
    [
        ([], EMPTY, "*L'agent a terminé sans écrire de réponse.*"),
        (
            [make_event("tool_use", {"tool": "Bash"}), make_event("tool_result", "0")],
            EMPTY,
            "*L'agent a terminé sans écrire de réponse.*",
        ),
        ([make_event("system", "", {"compact_metadata": {"trigger": "manual"}})], CLEAN, None),
        (
            [make_event("system", "", {"compact_metadata": {"trigger": "auto"}})],
            EMPTY,
            "*L'agent a terminé sans écrire de réponse.*",
        ),
        ([make_event("assistant", "Bonjour")], CLEAN, None),
        ([make_event("assistant", "Bonjour"), make_event("tool_use", {"tool": "Bash"})], CLEAN, None),
        (
            [make_event("error", "Process exited with code 1")],
            FAILED,
            "*Une erreur est survenue côté agent : Process exited with code 1*",
        ),
        ([RuntimeError("boom")], FAILED, "*Une erreur s'est produite, merci de réessayer.*"),
        (
            [make_event("error", "Session illisible"), make_event("error", "Process exited with code 1")],
            FAILED,
            "*Une erreur est survenue côté agent : Session illisible*\n\n"
            "*Une erreur est survenue côté agent : Process exited with code 1*",
        ),
        (
            [make_event("error", "Session illisible"), make_event("error", "Session illisible"), RuntimeError("boom")],
            FAILED,
            "*Une erreur est survenue côté agent : Session illisible*",
        ),
        (
            [make_event("error", "Trop de mémoire.", {"memory_kill": 0})],
            MEMORY,
            "*Une erreur est survenue côté agent : Trop de mémoire.*",
        ),
        ([limit_event()], LIMIT, None),
    ],
)
def test_run_turn_closes_its_turn_once_with_how_the_stream_ended_and_why(runner, mocker, events, outcome, note):
    mock_store = patch_store(mocker)
    mock_store.add_message.return_value = mocker.MagicMock(id=42)
    _, notify_done = patch_signals(mocker, runner)
    runner.backend.send_message = stream_of(*events)

    play(runner)

    mock_store.close_turn.assert_called_once_with("c1", outcome, 4, note)
    notify_done.assert_awaited_once_with("c1", 9)
    assert runner._running == {}


@pytest.mark.parametrize(
    ("fallback_events", "outcome"), [([make_event("assistant", "Bonjour")], CLEAN), ([limit_event()], LIMIT)]
)
def test_a_turn_rerouted_on_a_limit_is_closed_once_with_how_the_fallback_ended(
    runner, mocker, fallback_events, outcome
):
    mocker.patch("web.runner.config.AGENT_BACKEND", "cli")
    mocker.patch("web.runner.config.AGENT_FALLBACK_BACKEND", "cli-ollama")
    prepare = mocker.patch(
        "web.runner.prepare_turn", side_effect=lambda conv_id, backend, question_id: make_engine_turn(backend)
    )
    mock_store = patch_store(mocker)
    mock_store.add_message.return_value = mocker.MagicMock(id=42)
    runs = [[limit_event()], fallback_events]

    async def stream(**kwargs):
        for event in runs.pop(0):
            yield event

    runner.backend.send_message = stream

    play(runner)

    assert [call.args for call in prepare.call_args_list] == [("c1", "cli", 9), ("c1", "cli-ollama", 9)]
    mock_store.close_turn.assert_called_once_with("c1", outcome, 4, None)


def test_a_turn_failing_outside_the_stream_is_closed_and_the_user_is_told(runner, mocker):
    mock_store = patch_store(mocker)
    mocker.patch("web.runner.prepare_turn", side_effect=RuntimeError("s3 unreachable"))
    _, notify_done = patch_signals(mocker, runner)

    play(runner)

    mock_store.close_turn.assert_called_once_with("c1", FAILED, 4, "*Une erreur s'est produite, merci de réessayer.*")
    notify_done.assert_awaited_once_with("c1", 9)


def test_shutdown_closes_the_turns_it_interrupts_and_says_so(runner, mocker):
    mock_store = patch_store(mocker)
    started = asyncio.Event()

    async def stream(**kwargs):
        started.set()
        await asyncio.sleep(60)
        yield

    runner.backend.send_message = stream
    running = make_running()

    async def _run():
        runner._running[4] = running
        running.task = asyncio.create_task(runner._run_turn(running))
        await started.wait()
        await runner.shutdown()
        return running.task.cancelled()

    assert asyncio.run(_run())
    mock_store.close_turn.assert_called_once_with("c1", SHUTDOWN, 4, "*Interrompu (redémarrage serveur).*")


def test_a_clean_turn_chained_by_the_store_signals_the_queue_without_closing_the_stream(runner, mocker):
    mock_store = patch_store(mocker)
    mock_store.close_turn.return_value = Closed(4, make_running(turn_id=5, question_id=12).turn)
    notify, notify_done = patch_signals(mocker, runner)

    play(runner)

    notify.assert_awaited_with("c1", "queue")
    notify_done.assert_not_awaited()


def test_a_turn_already_closed_by_someone_else_signals_nothing_at_its_end(runner, mocker):
    mock_store = patch_store(mocker)
    mock_store.close_turn.return_value = None
    notify, notify_done = patch_signals(mocker, runner)

    play(runner)

    notify.assert_not_awaited()
    notify_done.assert_not_awaited()


def test_a_turn_closed_by_someone_else_says_when_its_engine_has_let_go(runner, mocker):
    """Until then the store holds the conversation's next turn back, whichever process would take it."""
    mock_store = patch_store(mocker)
    mock_store.close_turn.return_value = None

    play(runner)

    mock_store.release_turn.assert_called_once_with(4)


def test_a_turn_that_closes_itself_has_no_engine_to_release(runner, mocker):
    mock_store = patch_store(mocker)

    play(runner)

    mock_store.release_turn.assert_not_called()


def test_an_engine_is_put_away_before_its_turn_closes_even_when_the_session_mark_cannot_be_written(runner, mocker):
    mock_store = patch_store(mocker)
    mock_store.set_engine_state.side_effect = RuntimeError("db blip")
    order = []
    mock_store.close_turn.side_effect = lambda *args: order.append("turn closed") or Closed(4)
    running = make_running()

    async def stream(**kwargs):
        try:
            running.revoked = True
            yield make_event("assistant", "après")
        finally:
            order.append("engine put away")

    runner.backend.send_message = stream

    play(runner, running)

    assert order == ["engine put away", "turn closed"]


def test_a_turn_taken_back_gets_no_complexity_alert_under_its_interruption(runner, mocker):
    mock_store = patch_store(mocker)
    mock_store.get_conversation.return_value = mocker.MagicMock(messages=_complex_messages())
    running = make_running()

    async def stream(**kwargs):
        running.revoked = True
        yield make_event("assistant", "après")

    runner.backend.send_message = stream

    play(runner, running)

    mock_store.close_turn.assert_called_once_with("c1", STOPPED, 4, "*Interrompu.*")


def test_a_finished_turn_leaves_the_slot_before_it_is_closed(runner, mocker):
    mock_store = patch_store(mocker)
    seen = {}

    def record(conv_id, outcome, turn_id, note):
        seen["slot_free"] = turn_id not in runner._running
        return Closed(turn_id)

    mock_store.close_turn.side_effect = record

    play(runner)

    assert seen == {"slot_free": True}


def test_a_turn_the_store_could_not_close_leaves_the_slot_without_signalling(runner, mocker):
    mock_store = patch_store(mocker)
    mock_store.close_turn.side_effect = SQLAlchemyError("db down")
    notify, notify_done = patch_signals(mocker, runner)

    play(runner)

    assert runner._running == {}
    notify_done.assert_not_awaited()


def test_a_redis_failure_at_turn_end_still_closes_the_turn(runner, mocker, fake_redis):
    mock_store = patch_store(mocker)
    mocker.patch.object(fake_redis, "set", side_effect=ConnectionError("redis down"))
    runner.backend.send_message = stream_of(make_event("assistant", "Bonjour"))

    play(runner)

    mock_store.close_turn.assert_called_once_with("c1", CLEAN, 4, None)


def test_run_turn_surfaces_backend_error_event(runner, mocker):
    """A backend 'error' event (CLI exit 1 on a dash prompt) must reach the user."""
    mock_store = patch_store(mocker)
    runner.backend.send_message = stream_of(
        make_event("error", "Process exited with code 1: error: unknown option '- foo'")
    )

    play(runner, make_running(prompt="- foo"))

    assert "unknown option" in mock_store.close_turn.call_args.args[3], "backend error event was dropped"


def test_a_revoked_turn_stops_writing_messages(runner, mocker):
    mock_store = patch_store(mocker)
    mock_store.add_message.return_value = mocker.MagicMock(id=42)
    running = make_running()

    async def stream(**kwargs):
        yield make_event("assistant", "avant")
        running.revoked = True
        yield make_event("assistant", "après")
        yield make_event("tool_use", {"tool": "Bash"})

    runner.backend.send_message = stream

    play(runner, running)

    assert [call.args for call in mock_store.add_message.call_args_list] == [("c1", "assistant", "avant")]
    mock_store.update_message.assert_not_called()


def test_cancel_closes_the_turn_as_stopped_with_its_note(runner, mocker):
    mock_store = patch_store(mocker)

    assert asyncio.run(runner.cancel("c1")) is True

    mock_store.close_turn.assert_called_once_with("c1", STOPPED, note="*Interrompu.*", question_id=None)


def test_cancel_naming_a_question_whose_turn_has_ended_stops_nothing(runner, mocker):
    """The page's Stop is for the turn it shows; the turn that followed keeps its engine and its stream."""
    mock_store = patch_store(mocker)
    mock_store.close_turn.return_value = None
    _, notify_done = patch_signals(mocker, runner)
    following = runner._running[4] = make_running()

    assert asyncio.run(runner.cancel("c1", 7)) is False

    mock_store.close_turn.assert_called_once_with("c1", STOPPED, note="*Interrompu.*", question_id=7)
    notify_done.assert_not_awaited()
    assert not following.revoked


def test_cancel_closes_the_turn_before_the_engines_have_stopped(runner, mocker):
    """Cancel must free the conversation before the slow backend.cancel: an immediate resend is accepted."""
    mock_store = patch_store(mocker)
    backend_cancel_started = asyncio.Event()
    backend_cancel_may_finish = asyncio.Event()

    async def slow_backend_cancel(conv_id):
        backend_cancel_started.set()
        await backend_cancel_may_finish.wait()

    runner.backend.cancel = slow_backend_cancel
    runner._running[4] = make_running()

    async def _run():
        cancel_task = asyncio.create_task(runner.cancel("c1"))
        await backend_cancel_started.wait()
        closed, done = mock_store.close_turn.called, await runner.is_done("c1", 9)
        backend_cancel_may_finish.set()
        await cancel_task
        return closed, done

    mock_store.last_user_message_id.return_value = 9
    assert asyncio.run(_run()) == (True, True)


@pytest.mark.parametrize(
    ("closed", "conv_id", "revoked", "engines_stopped"),
    [(Closed(4), "c1", True, 1), (None, "c1", True, 0), (Closed(5), "c2", False, 0)],
    ids=["turn running here", "turn already closed elsewhere", "turn of another conversation"],
)
def test_cancel_stops_the_writes_of_the_turn_this_process_runs_in_the_conversation(
    runner, mocker, closed, conv_id, revoked, engines_stopped
):
    patch_store(mocker).close_turn.return_value = closed
    running = runner._running[4] = make_running(conv_id)

    asyncio.run(runner.cancel("c1"))

    assert running.revoked is revoked
    assert runner.backend.cancel.await_count == engines_stopped


def test_cancel_of_a_turn_another_process_runs_signals_it_and_that_process_stops_it(mocker, fake_redis):
    patch_store(mocker).close_turn.return_value = Closed(5)
    stopping, playing = make_runner(mocker, fake_redis), make_runner(mocker, fake_redis)
    running = playing._running[5] = make_running("c1", 5)

    async def _run():
        listening = asyncio.create_task(playing._revocation_loop())
        await listening_to_revocations(fake_redis)
        await stopping.cancel("c1")
        await until(lambda: running.revoked)
        await stop(listening)

    asyncio.run(_run())

    playing.backend.cancel.assert_awaited_with("c1")


def test_cancel_of_a_conversation_the_old_code_plays_sends_the_stop_it_listens_to(runner, mocker, fake_redis):
    patch_store(mocker).close_turn.return_value = Closed(None)

    async def _run():
        pubsub = fake_redis.pubsub()
        await pubsub.subscribe("autometa:cancel:c1")
        await pubsub.get_message()
        await runner.cancel("c1")
        return await pubsub.get_message(ignore_subscribe_messages=True, timeout=1)

    assert asyncio.run(_run())["data"] == "1"


def test_cancel_still_closes_the_turn_when_redis_cannot_carry_its_revocation(runner, mocker, caplog):
    patch_store(mocker).close_turn.return_value = Closed(5)
    mocker.patch("web.runner.get_redis", side_effect=RedisConnectionError("down"))

    with caplog.at_level(logging.WARNING, logger="web.runner"):
        assert asyncio.run(runner.cancel("c1")) is True

    assert "revocation of turn 5 not published" in caplog.text


def test_the_revocation_listener_outlives_a_redis_outage(runner, mocker, caplog):
    mocker.patch("web.runner.get_redis", side_effect=RedisConnectionError("down"))

    async def _run():
        listening = asyncio.create_task(runner._revocation_loop())
        await asyncio.sleep(0.2)
        alive = not listening.done()
        await stop(listening)
        return alive

    with caplog.at_level(logging.WARNING, logger="web.runner"):
        assert asyncio.run(_run()), "revocation listener died on a Redis outage"
    assert "revocation signals unavailable" in caplog.text


def test_the_revocation_listener_outlives_a_signal_it_cannot_read(runner, fake_redis, caplog):
    async def _run():
        listening = asyncio.create_task(runner._revocation_loop())
        await listening_to_revocations(fake_redis)
        await fake_redis.publish("autometa:revoked", "pas un tour")
        await asyncio.sleep(0.2)
        alive = not listening.done()
        await stop(listening)
        return alive

    with caplog.at_level(logging.ERROR, logger="web.runner"):
        assert asyncio.run(_run()), "revocation listener died on an unreadable signal"
    assert "revocation listener failed" in caplog.text


def test_cancel_all_backends_calls_get_agent_for_both_backends_when_fallback_configured(runner, mocker):
    mocker.patch("web.runner.config.AGENT_BACKEND", "cli")
    mocker.patch("web.runner.config.AGENT_FALLBACK_BACKEND", "cli-ollama")
    spy = mocker.patch("web.runner.get_agent", return_value=mocker.MagicMock(cancel=mocker.AsyncMock()))

    asyncio.run(runner._cancel_all_backends("c1"))

    assert {call.args[0] for call in spy.call_args_list} == {"cli", "cli-ollama"}


def test_cancel_closes_the_question_that_was_running(runner, fake_redis, mocker):
    mock_store = patch_store(mocker)
    latest = {"question": 5}
    mock_store.last_user_message_id.side_effect = lambda conv_id: latest["question"]
    mock_store.close_turn.side_effect = lambda conv_id, outcome, **named: latest.update(question=9) or Closed(4)

    async def _run():
        await runner.cancel("c1")
        return await fake_redis.get("autometa:done:c1")

    assert asyncio.run(_run()) == "5"


def test_a_stopped_turn_ending_late_leaves_the_turn_that_replaced_it_alone(runner, mocker):
    """An old run still letting go of its engine must neither evict nor end the same conversation's new turn."""
    mock_store = patch_store(mocker)
    mock_store.last_user_message_id.return_value = 9
    old_can_finish = asyncio.Event()

    async def old_stream(**kwargs):
        await old_can_finish.wait()
        return
        yield

    runner.backend.send_message = old_stream
    old, new = make_running(turn_id=4), make_running(turn_id=5, question_id=9)

    async def _run():
        runner._running[4] = old
        old.task = asyncio.create_task(runner._run_turn(old))
        await asyncio.sleep(0.05)

        await runner.cancel("c1")
        await runner.submit("c1", 9, "renvoi")
        runner._running[5] = new
        mock_store.close_turn.reset_mock()
        mock_store.close_turn.return_value = None

        old_can_finish.set()
        await asyncio.wait_for(old.task, 1)
        return await runner.is_done("c1", 9)

    assert not asyncio.run(_run()), "the late stopped turn closed the stream of the turn that replaced it"
    assert runner._running == {5: new}
    assert [call.args[2] for call in mock_store.close_turn.call_args_list] == [4]


def test_heartbeat_revokes_the_local_turns_the_store_no_longer_lists(runner, mocker):
    mock_store = patch_store(mocker)
    mock_store.beat.side_effect = lambda turn_ids: {1}
    kept, taken_back = make_running("c1", 1), make_running("c2", 2)
    runner._running = {1: kept, 2: taken_back}

    async def _run():
        heartbeat = asyncio.create_task(runner._heartbeat_loop())
        await until(lambda: taken_back.revoked)
        await stop(heartbeat)

    asyncio.run(_run())

    mock_store.beat.assert_called_once_with([1, 2])
    assert not kept.revoked
    runner.backend.cancel.assert_awaited_once_with("c2")


def test_heartbeat_stops_the_engines_of_the_turns_taken_back_together_not_one_after_another(runner, mocker):
    patch_store(mocker).beat.side_effect = lambda turn_ids: set()
    taken_back = [make_running("c1", 1), make_running("c2", 2)]
    runner._running = {running.turn.id: running for running in taken_back}
    stopping = {"c1": asyncio.Event(), "c2": asyncio.Event()}

    async def slow_cancel(conv_id):
        stopping[conv_id].set()
        await asyncio.gather(*(event.wait() for event in stopping.values()))

    runner.backend.cancel = slow_cancel

    async def _run():
        heartbeat = asyncio.create_task(runner._heartbeat_loop())
        await until(lambda: all(event.is_set() for event in stopping.values()))
        await stop(heartbeat)

    asyncio.run(_run())

    assert all(running.revoked for running in taken_back)


def test_heartbeat_stops_again_the_engines_of_a_turn_already_taken_back(runner, mocker):
    """Stop can land before the engine has started: the first cancel finds nothing to stop."""
    patch_store(mocker).beat.side_effect = lambda turn_ids: set()
    taken_back = make_running("c1", 1)
    taken_back.revoked = True
    runner._running = {1: taken_back}

    async def _run():
        heartbeat = asyncio.create_task(runner._heartbeat_loop())
        await until(lambda: runner.backend.cancel.await_count)
        await stop(heartbeat)

    asyncio.run(_run())

    runner.backend.cancel.assert_awaited_with("c1")


def test_a_turn_taken_back_before_its_engine_starts_never_starts_it(runner, mocker):
    patch_store(mocker)
    patch_signals(mocker, runner)
    runner.backend.send_message = mocker.Mock(side_effect=stream_of(make_event("assistant", "never asked")))
    running = make_running()
    running.revoked = True

    play(runner, running)

    runner.backend.send_message.assert_not_called()


def test_heartbeat_survives_a_store_error(runner, mocker, caplog):
    """A DB blip must not kill the heartbeat — the sweep of every worker relies on it."""
    patch_store(mocker).beat.side_effect = RuntimeError("db blip")

    async def _run():
        heartbeat = asyncio.create_task(runner._heartbeat_loop())
        await asyncio.sleep(0.2)
        alive = not heartbeat.done()
        await stop(heartbeat)
        return alive

    with caplog.at_level(logging.ERROR, logger="web.runner"):
        assert asyncio.run(_run()), "heartbeat loop died on a store error"
    assert any("heartbeat loop iteration failed" in r.getMessage() for r in caplog.records)


def test_sweep_releases_the_lost_turns_with_the_note_that_fits_each(runner, mocker):
    mock_store = patch_store(mocker)
    mock_store.lost_turns.return_value = [
        ("dead-worker", 4, "running"),
        ("never-sent", 5, "opening"),
        ("before-the-table", None, None),
    ]
    mock_store.last_user_message_id.side_effect = {"dead-worker": 9, "never-sent": 6, "before-the-table": 3}.get
    runner._running[7] = make_running("c-mine", 7)
    _, notify_done = patch_signals(mocker, runner)

    async def _run():
        sweep = asyncio.create_task(runner._sweep_loop())
        await until(lambda: notify_done.await_count == 3)
        await stop(sweep)

    asyncio.run(_run())

    assert mock_store.lost_turns.call_args.args[0] == [7]
    assert [call.args for call in mock_store.close_turn.call_args_list] == [
        ("dead-worker", LOST, 4, "*Interrompu (redémarrage serveur).*"),
        ("never-sent", LOST, 5, "*Interrompu (la demande n'est pas partie).*"),
        ("before-the-table", LOST, None, "*Interrompu (tâche bloquée).*"),
    ]
    assert [call.args for call in notify_done.await_args_list] == [
        ("dead-worker", 9),
        ("never-sent", 6),
        ("before-the-table", 3),
    ]


def test_sweep_leaves_a_turn_of_the_old_code_to_its_worker_while_that_worker_lives(runner, mocker, fake_redis):
    mock_store = patch_store(mocker)
    mock_store.lost_turns.return_value = [("played-by-old-code", None, None), ("old-worker-gone", None, None)]
    mock_store.last_user_message_id.return_value = 3
    _, notify_done = patch_signals(mocker, runner)

    async def _run():
        await fake_redis.set("autometa:running:played-by-old-code", "old-alive")
        await fake_redis.set("autometa:worker:old-alive", "1")
        await fake_redis.set("autometa:running:old-worker-gone", "old-dead")
        sweep = asyncio.create_task(runner._sweep_loop())
        await until(lambda: notify_done.await_count == 1)
        await stop(sweep)

    asyncio.run(_run())

    assert [call.args[0] for call in mock_store.close_turn.call_args_list] == ["old-worker-gone"]


def test_sweep_signals_nothing_for_a_turn_someone_else_already_closed(runner, mocker):
    mock_store = patch_store(mocker)
    mock_store.lost_turns.return_value = [("c1", 4, "running")]
    mock_store.close_turn.return_value = None
    _, notify_done = patch_signals(mocker, runner)

    async def _run():
        sweep = asyncio.create_task(runner._sweep_loop())
        await until(lambda: mock_store.close_turn.called)
        await stop(sweep)

    asyncio.run(_run())

    notify_done.assert_not_awaited()


def test_sweep_survives_a_store_error(runner, mocker, caplog):
    patch_store(mocker).lost_turns.side_effect = RuntimeError("db blip")

    async def _run():
        sweep = asyncio.create_task(runner._sweep_loop())
        await asyncio.sleep(0.2)
        alive = not sweep.done()
        await stop(sweep)
        return alive

    with caplog.at_level(logging.ERROR, logger="web.runner"):
        assert asyncio.run(_run()), "sweep loop died on a store error"
    assert any("lost-turn sweep failed" in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize(
    ("end", "outcome"),
    [
        (StreamEnd(completed=True, status="ok"), CLEAN),
        (StreamEnd(completed=True, status="ok", answered=False), EMPTY),
        (StreamEnd(completed=False, status="ok"), BUDGET),
        (StreamEnd(completed=False, status="ok", answered=False), BUDGET),
        (StreamEnd(completed=True, status="error"), FAILED),
        (StreamEnd(completed=True, status="error", memory_killed=True), MEMORY),
        (StreamEnd(completed=False, status="error"), FAILED),
        (StreamEnd(completed=True, status="error", limit_reset=LIMIT_RESET, limit_message="Limite."), LIMIT),
        (StreamEnd(completed=True, status="ok", limit_reset=LIMIT_RESET), LIMIT),
    ],
)
def test_turn_outcome(end, outcome):
    assert turn_outcome(end) == outcome


def test_notify_publishes_update(runner, fake_redis):
    async def _run():
        pubsub = fake_redis.pubsub()
        await pubsub.subscribe("autometa:conv:c1")
        await pubsub.get_message()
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


@pytest.mark.parametrize("error", [RedisConnectionError("down"), OSError("no route")])
@pytest.mark.parametrize("signal", [("notify", ("c1",)), ("notify_done", ("c1", 42))])
def test_a_signal_redis_cannot_take_is_dropped_with_a_warning(runner, mocker, caplog, signal, error):
    mocker.patch("web.runner.get_redis", side_effect=error)
    name, args = signal

    with caplog.at_level(logging.WARNING, logger="web.runner"):
        asyncio.run(getattr(runner, name)(*args))

    assert "not published" in caplog.text


@pytest.mark.parametrize(
    ("name", "args"),
    [("submit", ("c1\r\nFAUX", 3, "p")), ("notify", ("c1\r\nFAUX",)), ("notify_done", ("c1\r\nFAUX", 42))],
)
def test_a_conversation_id_is_logged_without_its_line_breaks(runner, mocker, caplog, name, args):
    patch_store(mocker).submit_turn.return_value = False
    mocker.patch("web.runner.get_redis", side_effect=RedisConnectionError("down"))

    with caplog.at_level(logging.INFO, logger="web.runner"):
        asyncio.run(getattr(runner, name)(*args))

    logged = [r.getMessage() for r in caplog.records if "FAUX" in r.getMessage()]
    assert logged and all("c1FAUX" in line and "\n" not in line for line in logged)


@pytest.mark.parametrize("error", [RedisConnectionError("down"), OSError("no route")])
def test_an_engine_is_not_held_as_limited_when_redis_is_unreachable(mocker, error):
    mocker.patch("web.runner.get_redis", side_effect=error)

    assert asyncio.run(is_limited("cli")) is False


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
        await pubsub.get_message()
        await runner.notify("c1")
        await asyncio.sleep(0.05)
        msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1)
        assert msg is not None and msg["data"] == "update"
        await pubsub.unsubscribe()
        await pubsub.aclose()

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

    asyncio.run(runner._run_turn(make_running()))

    spans_by_name = {s.name: s for s in exporter.get_finished_spans()}
    tool_span_id = spans_by_name["agent.tool"].context.span_id
    assert inner_parent_ids == [tool_span_id], (
        "inner span should be parented by agent.tool — meaning agent.tool was current"
    )


def test_run_turn_tool_call_budget_exceeded(mocker, fake_redis):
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
        await runner._run_turn(make_running())
        mock_store.close_turn.assert_called_once_with(
            "c1",
            BUDGET,
            4,
            "*Budget de 3 appels d'outils dépassé — arrêt automatique. Relancez avec une question plus ciblée.*",
        )
        runner.backend.cancel.assert_awaited_once_with("c1")
        assert [c.args[1] for c in mock_store.add_message.call_args_list] == ["tool_use", "tool_result"] * 2
        assert await runner.is_done("c1", 9)

    asyncio.run(_run())


def test_run_turn_no_budget_when_disabled(mocker, fake_redis):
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
        await runner._run_turn(make_running())
        mock_store.close_turn.assert_called_once_with("c1", CLEAN, 4, None)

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


def test_run_turn_emits_completion_log(runner, mocker, caplog):
    patch_store(mocker)

    with caplog.at_level(logging.INFO, logger="web.runner"):
        asyncio.run(runner._run_turn(make_running()))

    matches = [r for r in caplog.records if r.message == "agent.run.completed"]
    assert len(matches) == 1
    record = matches[0]
    assert getattr(record, "session.id") == "c1"
    assert getattr(record, "agent.tool_calls") == 0
    assert getattr(record, "agent.status") == "ok"
    assert isinstance(getattr(record, "agent.duration"), float)


def test_run_turn_emits_tool_completion_log(runner, mocker, caplog):
    async def tool_stream(**kwargs):
        yield make_event("tool_use", {"tool": "bash"})
        yield make_event("tool_result", {"result": "ok"})

    runner.backend.send_message = tool_stream
    patch_store(mocker)

    with caplog.at_level(logging.INFO, logger="web.runner"):
        asyncio.run(runner._run_turn(make_running()))

    tool_logs = [r for r in caplog.records if r.message == "agent.tool.completed"]
    assert len(tool_logs) == 1
    record = tool_logs[0]
    assert getattr(record, "tool.name") == "bash"
    assert getattr(record, "session.id") == "c1"
    assert isinstance(getattr(record, "tool.duration"), float)

    run_logs = [r for r in caplog.records if r.message == "agent.run.completed"]
    assert len(run_logs) == 1
    assert getattr(run_logs[0], "agent.tool_calls") == 1


def test_run_turn_emits_error_status_on_exception(runner, mocker, caplog):
    async def failing_stream(**kwargs):
        raise RuntimeError("boom")
        yield  # noqa: F841

    runner.backend.send_message = failing_stream
    patch_store(mocker)

    with caplog.at_level(logging.INFO, logger="web.runner"):
        asyncio.run(runner._run_turn(make_running()))

    matches = [r for r in caplog.records if r.message == "agent.run.completed"]
    assert len(matches) == 1
    assert getattr(matches[0], "agent.status") == "error"


def _complex_messages(n=41):
    return [Message(type="user", content="q") for _ in range(n)]


@pytest.mark.parametrize(
    ("events", "outcome", "alerted"),
    [
        ([make_event("assistant", "Bonjour")], CLEAN, True),
        ([], EMPTY, False),
        ([make_event("assistant", "Bonjour"), make_event("error", "boom")], FAILED, False),
        ([limit_event()], LIMIT, False),
    ],
)
def test_only_an_answered_turn_closes_on_the_complexity_alert(runner, mocker, events, outcome, alerted):
    mock_store = patch_store(mocker)
    mock_store.get_conversation.return_value = mocker.MagicMock(messages=_complex_messages())
    runner.backend.send_message = stream_of(*events)

    play(runner)

    _, closed_as, _, note = mock_store.close_turn.call_args.args
    assert closed_as == outcome
    assert (note == complexity.ALERT_MESSAGE) is alerted
    assert complexity.ALERT_MESSAGE not in [c.args[2] for c in mock_store.add_message.call_args_list]


def test_a_turn_over_its_tool_budget_closes_on_both_its_notes_apart(runner, mocker):
    mocker.patch("web.runner.config.MAX_TOOL_CALLS", 1)
    mock_store = patch_store(mocker)
    mock_store.get_conversation.return_value = mocker.MagicMock(messages=_complex_messages())
    runner.backend.send_message = stream_of(make_event("tool_use", {"tool": "Bash"}))

    play(runner)

    budget, alert = mock_store.close_turn.call_args.args[3].split("\n\n")
    assert budget.startswith("*Budget de 1 appels") and alert == complexity.ALERT_MESSAGE


@pytest.mark.parametrize(
    "conversation",
    [
        {"messages": _complex_messages() + [Message(type="assistant", content=complexity.ALERT_MESSAGE)]},
        {"messages": [Message(type="user", content="q")]},
        None,
    ],
    ids=["already alerted", "simple", "database down"],
)
def test_an_answered_turn_closes_without_an_alert_that_is_not_due(runner, mocker, conversation):
    mock_store = patch_store(mocker)
    if conversation:
        mock_store.get_conversation.return_value = mocker.MagicMock(**conversation)
    else:
        mock_store.get_conversation.side_effect = RuntimeError("db blip")
    runner.backend.send_message = stream_of(make_event("assistant", "Bonjour"))

    play(runner)

    mock_store.close_turn.assert_called_once_with("c1", CLEAN, 4, None)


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


def test_run_turn_limit_event_stores_verbatim_and_alerts(runner, mocker, fake_redis):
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

    asyncio.run(runner._run_turn(make_running()))

    stored = [c.args for c in mock_store.add_message.call_args_list if c.args[1] == "limit"]
    assert stored == [("c1", "limit", "Vous avez atteint la limite d'utilisation du modèle Claude.")]
    # Not stored as a generic assistant/error message — it renders as its own callout.
    assert not any(a[1] == "assistant" for a in mock_store.add_message.call_args_list)
    alert.assert_awaited_once_with("2026-07-20T17:00:00+00:00")
