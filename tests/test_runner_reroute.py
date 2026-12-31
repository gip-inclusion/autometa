"""Un tour coupé par la limite d'usage est rejoué une fois sur le moteur de secours."""

import asyncio

import fakeredis.aioredis
import pytest
from sqlalchemy.exc import OperationalError

from web import runner
from web.agents.base import AgentMessage
from web.runner import EngineTurn, Running, TaskRunner
from web.stores.turns import CLEAN, FAILED, LIMIT, Closed, Turn

RESET = "2026-09-08T20:00:00+00:00"


def _limit():
    # Why: _stream_turn vide event.raw après traitement — chaque test a besoin du sien.
    return AgentMessage(type="limit", content="limite", raw={"reset": RESET})


SESSIONS = {"cli": "s1", "cli-ollama": "s2"}


def _prepared(conv_id, backend, question_id):
    return EngineTurn(backend, SESSIONS[backend], [], question_id)


def _stream(*msgs):
    async def gen(**kwargs):
        for m in msgs:
            yield m

    return gen


def _backend(mocker, *events):
    b = mocker.MagicMock()
    b.send_message = _stream(*events)
    return b


def _recording_backend(mocker, sent):
    """Moteur qui répond « repris » et note dans `sent` les arguments qu'il a reçus."""
    b = mocker.MagicMock()

    def capture(**kwargs):
        sent.update(kwargs)
        return _stream(AgentMessage(type="assistant", content="repris"))()

    b.send_message = capture
    return b


def _taken(r):
    """Le tour 5 de la conversation c1, pris par ce runner comme le fait la boucle consumer."""
    running = Running(Turn(5, "c1", 3, "p", None))
    r._running[5] = running
    return running


def _play(r):
    asyncio.run(r._run_turn(_taken(r)))


def _starts_on_the_fallback(mocker):
    mocker.patch("web.runner.pick_backend", new=mocker.AsyncMock(return_value="cli-ollama"))


@pytest.fixture
def fake_redis():
    return fakeredis.aioredis.FakeRedis(decode_responses=True)


@pytest.fixture(autouse=True)
def _isolate(mocker, fake_redis):
    mocker.patch("web.runner.config.AGENT_BACKEND", "cli")
    mocker.patch("web.runner.config.AGENT_FALLBACK_BACKEND", "cli-ollama")
    mocker.patch("web.runner.get_redis", return_value=fake_redis)
    mocker.patch("web.runner.session_sync")
    mocker.patch("web.runner._check_failure")
    mocker.patch("web.runner.prepare_turn", side_effect=_prepared)
    mocker.patch("web.runner.uploads")
    mocker.patch.object(runner.store, "close_turn", return_value=Closed(5))
    mocker.patch.object(runner.store, "get_conversation", return_value=None)
    mocker.patch.object(runner.store, "add_message", return_value=mocker.Mock(id=1))
    mocker.patch.object(runner.store, "set_engine_state")
    mocker.patch.object(runner.store, "last_user_message_id", return_value=1)
    mocker.patch.object(TaskRunner, "_alert_usage_limit_once", new=mocker.AsyncMock())


def test_limit_reroutes_once_to_the_fallback(mocker):
    marked = mocker.patch("web.runner.mark_backend_limited", new=mocker.AsyncMock())
    agents = mocker.patch(
        "web.runner.get_agent",
        side_effect=[
            _backend(mocker, _limit()),
            _backend(mocker, AgentMessage(type="assistant", content="repris")),
        ],
    )

    _play(TaskRunner())

    marked.assert_awaited_once_with("cli", RESET)
    assert [c.args[0] for c in agents.call_args_list] == ["cli", "cli-ollama"]


def test_the_replay_runs_the_turn_prepared_for_the_fallback(mocker):
    """B1 : le rejeu passe par le même calcul de session que la boucle consumer, pour le secours."""
    mocker.patch("web.runner.mark_backend_limited", new=mocker.AsyncMock())
    catchup = [{"role": "user", "content": "rattrapage"}]
    mocker.patch(
        "web.runner.prepare_turn",
        side_effect=lambda conv_id, backend, question_id: EngineTurn(
            backend, SESSIONS[backend], catchup if backend == "cli-ollama" else [], 3
        ),
    )
    sent = {}
    mocker.patch("web.runner.get_agent", side_effect=[_backend(mocker, _limit()), _recording_backend(mocker, sent)])

    _play(TaskRunner())

    assert [c.args for c in runner.prepare_turn.call_args_list] == [("c1", "cli", 3), ("c1", "cli-ollama", 3)]
    assert sent["session_id"] == "s2"
    assert sent["history"] == catchup


def test_no_second_reroute_when_the_fallback_also_hits_a_limit(mocker):
    mocker.patch("web.runner.mark_backend_limited", new=mocker.AsyncMock())
    agents = mocker.patch("web.runner.get_agent", return_value=_backend(mocker, _limit()))

    _starts_on_the_fallback(mocker)
    _play(TaskRunner())

    assert agents.call_count == 1


def test_no_reroute_without_a_fallback_configured(mocker):
    mocker.patch("web.runner.config.AGENT_FALLBACK_BACKEND", "")
    mocker.patch("web.runner.mark_backend_limited", new=mocker.AsyncMock())
    agents = mocker.patch("web.runner.get_agent", return_value=_backend(mocker, _limit()))

    _play(TaskRunner())

    assert agents.call_count == 1


def _limit_notices():
    return [c.args[2] for c in runner.store.add_message.call_args_list if c.args[1] == "limit"]


def test_without_fallback_the_engines_own_limit_message_is_shown(mocker):
    mocker.patch("web.runner.config.AGENT_FALLBACK_BACKEND", "")
    mocker.patch("web.runner.get_agent", return_value=_backend(mocker, _limit()))

    _play(TaskRunner())

    assert _limit_notices() == ["limite"]


def test_a_limited_fallback_ends_on_the_all_engines_limit_message(mocker):
    """Claude, puis le secours, puis le constat qu'il n'y a plus de crédit nulle part."""
    mocker.patch("web.runner.get_agent", return_value=_backend(mocker, _limit()))

    _starts_on_the_fallback(mocker)
    _play(TaskRunner())

    assert len(_limit_notices()) == 1
    assert "modèle de secours" in _limit_notices()[0]


def test_no_reroute_to_a_fallback_that_is_itself_limited(mocker, fake_redis):
    agents = mocker.patch("web.runner.get_agent", return_value=_backend(mocker, _limit()))

    async def _go():
        await fake_redis.set(runner.limit_key("cli-ollama"), "1")
        r = TaskRunner()
        await r._run_turn(_taken(r))

    asyncio.run(_go())

    assert agents.call_count == 1
    assert "modèle de secours" in _limit_notices()[0]


def test_every_limit_is_recorded_even_without_fallback(mocker):
    """B7 : la clé protège aussi les titres et tags — sans elle, le garde-fou de web.llm reste muet."""
    mocker.patch("web.runner.config.AGENT_FALLBACK_BACKEND", "")
    marked = mocker.patch("web.runner.mark_backend_limited", new=mocker.AsyncMock())
    mocker.patch("web.runner.get_agent", return_value=_backend(mocker, _limit()))

    _play(TaskRunner())

    marked.assert_awaited_once_with("cli", RESET)


def test_no_limit_message_when_the_fallback_takes_over(mocker):
    """La bascule est muette côté utilisateur : le tour n'est pas perdu, donc le message brut de
    limite n'a rien à faire dans le fil, et aucun marqueur ne le remplace."""
    mocker.patch("web.runner.mark_backend_limited", new=mocker.AsyncMock())
    mocker.patch(
        "web.runner.get_agent",
        side_effect=[_backend(mocker, _limit()), _backend(mocker, AgentMessage(type="assistant", content="repris"))],
    )

    _play(TaskRunner())

    assert not any(c.args[1] == "limit" for c in runner.store.add_message.call_args_list)


def test_a_turn_routed_straight_to_the_fallback_stays_silent_too(mocker):
    """Le gros du temps de panne se passe sans événement `limit` : pick_backend route directement.
    Ces tours-là non plus ne signalent rien à l'utilisateur."""
    mocker.patch("web.runner.get_agent", return_value=_backend(mocker, AgentMessage(type="assistant", content="ok")))

    _starts_on_the_fallback(mocker)
    _play(TaskRunner())

    assert not any(c.args[1] == "limit" for c in runner.store.add_message.call_args_list)


def test_each_reroute_is_journalised_for_the_operator(mocker):
    """Pendant une panne de quota, ce log est le seul moyen de savoir combien de conversations
    partent au secours — un `info` en texte libre ne se compte pas."""
    mocker.patch("web.runner.mark_backend_limited", new=mocker.AsyncMock())
    mocker.patch(
        "web.runner.get_agent",
        side_effect=[_backend(mocker, _limit()), _backend(mocker, AgentMessage(type="assistant", content="repris"))],
    )
    warn = mocker.patch.object(runner.logger, "warning")

    _play(TaskRunner())

    logged = [c for c in warn.call_args_list if c.args[0] == "agent.backend.rerouted"]
    assert len(logged) == 1
    assert logged[0].kwargs["extra"] == {
        "session.id": "c1",
        "agent.backend_from": "cli",
        "agent.backend_to": "cli-ollama",
        "agent.limit_reset": RESET,
    }


def test_the_conversation_stays_open_until_the_fallback_answers(mocker):
    mocker.patch("web.runner.mark_backend_limited", new=mocker.AsyncMock())
    done = mocker.patch.object(TaskRunner, "notify_done", new=mocker.AsyncMock())
    observed = {}

    async def fallback_stream(**kwargs):
        observed["done"] = done.await_count
        observed["released"] = runner.store.close_turn.call_count
        yield AgentMessage(type="assistant", content="repris")

    second = mocker.MagicMock()
    second.send_message = fallback_stream
    mocker.patch("web.runner.get_agent", side_effect=[_backend(mocker, _limit()), second])

    _play(TaskRunner())

    assert observed == {"done": 0, "released": 0}
    done.assert_awaited_once_with("c1", 3)
    runner.store.close_turn.assert_called_once_with("c1", CLEAN, 5, None)


def test_a_successful_first_pass_still_advances_its_marker(mocker):
    mocker.patch("web.runner.get_agent", return_value=_backend(mocker, AgentMessage(type="assistant", content="ok")))

    _play(TaskRunner())

    runner.store.set_engine_state.assert_called_once_with("c1", "cli", session_id="s1", seen_through=3, told={})


def test_the_usage_limit_alert_fires_even_when_the_fallback_takes_over(mocker):
    """En régime nominal toutes les conversations sont reroutées : si l'alerte restait sous
    `release`, personne ne serait jamais prévenu que le moteur primaire est épuisé."""
    alert = mocker.patch.object(TaskRunner, "_alert_usage_limit_once", new=mocker.AsyncMock())
    mocker.patch("web.runner.mark_backend_limited", new=mocker.AsyncMock())
    mocker.patch(
        "web.runner.get_agent",
        side_effect=[_backend(mocker, _limit()), _backend(mocker, AgentMessage(type="assistant", content="repris"))],
    )

    _play(TaskRunner())

    alert.assert_awaited_once_with(RESET)


def test_a_cancel_during_the_replay_window_stops_the_replay(mocker, fake_redis):
    """Arrêter reprend le tour entre les deux passes : le secours ne répond pas dans un tour coupé."""
    sent = {}
    backends = {"cli": _backend(mocker, _limit()), "cli-ollama": _recording_backend(mocker, sent)}
    for b in backends.values():
        b.cancel = mocker.AsyncMock()
    mocker.patch("web.runner.get_agent", side_effect=lambda name: backends[name])
    r = TaskRunner()

    async def cancel_now(*_):
        await r.cancel("c1")

    mocker.patch("web.runner.mark_backend_limited", new=mocker.AsyncMock(side_effect=cancel_now))

    _play(r)

    assert sent == {}


def test_an_unresolvable_backend_frees_the_conversation(mocker):
    """get_agent lève hors du flux : sans filet la conversation resterait en cours sans personne."""
    mocker.patch("web.runner.get_agent", side_effect=ValueError("Unknown AGENT_BACKEND: ollama"))
    done = mocker.patch.object(TaskRunner, "notify_done", new=mocker.AsyncMock())
    r = TaskRunner()

    _play(r)

    assert r._running == {}
    runner.store.close_turn.assert_called_once_with("c1", FAILED, 5, "*Une erreur s'est produite, merci de réessayer.*")
    done.assert_awaited_once_with("c1", 3)


def test_a_failed_replay_setup_still_releases_the_conversation(mocker):
    marked = mocker.patch("web.runner.mark_backend_limited", new=mocker.AsyncMock())
    done = mocker.patch.object(TaskRunner, "notify_done", new=mocker.AsyncMock())
    mocker.patch("web.runner.get_agent", return_value=_backend(mocker, _limit()))
    mocker.patch("web.runner.prepare_turn", side_effect=[_prepared("c1", "cli", 3), RuntimeError("boum")])
    r = TaskRunner()

    _play(r)

    marked.assert_awaited_once_with("cli", RESET)
    runner.store.close_turn.assert_called_once_with("c1", LIMIT, 5, "limite")
    runner.store.add_message.assert_not_called()
    done.assert_awaited_once_with("c1", 3)
    assert r._running == {}


def test_a_turn_the_database_cannot_close_is_left_to_the_sweep(mocker):
    mocker.patch("web.runner.mark_backend_limited", new=mocker.AsyncMock())
    done = mocker.patch.object(TaskRunner, "notify_done", new=mocker.AsyncMock())
    mocker.patch("web.runner.get_agent", return_value=_backend(mocker, _limit()))
    mocker.patch("web.runner.prepare_turn", side_effect=[_prepared("c1", "cli", 3), RuntimeError("postgres down")])
    mocker.patch.object(runner.store, "close_turn", side_effect=OperationalError("close", {}, Exception("down")))
    r = TaskRunner()

    _play(r)

    assert r._running == {}
    done.assert_not_awaited()


def test_the_replay_is_abandoned_when_the_turn_was_closed_elsewhere(mocker):
    mocker.patch("web.runner.mark_backend_limited", new=mocker.AsyncMock())
    done = mocker.patch.object(TaskRunner, "notify_done", new=mocker.AsyncMock())
    agents = mocker.patch("web.runner.get_agent", return_value=_backend(mocker, _limit()))
    mocker.patch.object(runner.store, "close_turn", return_value=None)
    r = TaskRunner()
    running = _taken(r)

    def closed_meanwhile(conv_id, backend, question_id):
        running.revoked = backend == "cli-ollama"
        return _prepared(conv_id, backend, question_id)

    mocker.patch("web.runner.prepare_turn", side_effect=closed_meanwhile)

    asyncio.run(r._run_turn(running))

    assert agents.call_count == 1
    done.assert_not_awaited()


def test_a_successful_first_pass_still_releases_the_conversation(mocker):
    done = mocker.patch.object(TaskRunner, "notify_done", new=mocker.AsyncMock())
    mocker.patch("web.runner.get_agent", return_value=_backend(mocker, AgentMessage(type="assistant", content="ok")))

    _play(TaskRunner())

    done.assert_awaited_once_with("c1", 3)
    runner.store.close_turn.assert_called_once_with("c1", CLEAN, 5, None)
