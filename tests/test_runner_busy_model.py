"""Conversations ouvertes sur le modèle plus léger quand l'usage de Claude est haut, avec le vrai runner et la vraie base."""

import asyncio
from datetime import timedelta

import fakeredis
import fakeredis.aioredis
import pytest

from tests.conftest import truncate_all_tables
from web.agents.fake import FakeBackend
from web.database import store
from web.engine_limits import Usage
from web.helpers import utcnow
from web.runner import (
    BUSY_MODEL_NOTICE,
    REROUTED_BUSY_MODEL_NOTICE,
    Running,
    TaskRunner,
    open_on_busy_model,
    prepare_turn,
)

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("_db")]


@pytest.fixture
def sends(mocker, tmp_path):
    """Les tours demandés au moteur, qui répond sans modèle et reprend toute session."""
    # Why: le runner prend tout tour prêt de la base, y compris celui qu'un autre test y aurait laissé.
    truncate_all_tables()
    # Why: chaque question tourne dans sa propre boucle, et un client Redis reste lié à la sienne.
    new_redis = lambda: fakeredis.aioredis.FakeRedis(server=fakeredis.FakeServer(), decode_responses=True)  # noqa: E731
    mocker.patch("web.runner.get_redis", side_effect=new_redis)
    mocker.patch("web.runner.config.AGENT_BACKEND", "cli")
    mocker.patch("web.runner.config.AGENT_FALLBACK_BACKEND", "cli-ollama")
    mocker.patch("web.runner.session_sync").get_session_path.return_value = tmp_path / "absent.jsonl"
    mocker.patch("web.runner.notify_alert_channel")
    backend = FakeBackend()
    mocker.patch("web.runner.get_agent", return_value=backend)
    yield mocker.spy(backend, "send_message")
    truncate_all_tables()


def use(mocker, share: float) -> None:
    window = {"utilization": share, "resetsAt": utcnow() + timedelta(hours=2)}
    mocker.patch("web.runner.claude_usage", return_value=Usage(taken_at=utcnow(), five_hour=window))


def ask(question: str, conv_id: str | None = None) -> str:
    """Joue une question jusqu'au bout, dans une conversation neuve ou déjà ouverte, sur un runner qui vient de démarrer."""
    conv_id = conv_id or store.create_conversation(user_id="alice@example.com").id
    store.submit_turn(conv_id, store.start_turn(conv_id, question).id, question)
    asyncio.run(TaskRunner()._run_turn(Running(store.take_turn("w"))))
    return conv_id


def models(sends) -> list[str | None]:
    return [call.kwargs["model"] for call in sends.call_args_list]


def thread(conv_id: str) -> list[tuple[str, str]]:
    return [(m.type, m.content) for m in store.get_conversation(conv_id).messages]


def test_a_conversation_opened_when_usage_is_high_keeps_its_model_and_says_it_once(mocker, sends):
    use(mocker, 0.85)
    conv_id = ask("q0")
    use(mocker, 0.10)
    ask("q1", conv_id)
    use(mocker, 0.90)
    ask("q2", conv_id)

    assert models(sends) == ["sonnet"] * 3
    assert thread(conv_id)[:3] == [
        ("user", "q0"),
        ("model_notice", BUSY_MODEL_NOTICE),
        ("assistant", "Réponse factice : q0"),
    ]
    assert [kind for kind, _ in thread(conv_id)].count("model_notice") == 1


@pytest.mark.parametrize("share", [0.10, 0.84])
def test_below_the_threshold_a_new_conversation_uses_the_usual_model(mocker, sends, share):
    use(mocker, share)

    assert "model_notice" not in [kind for kind, _ in thread(ask("q0"))]
    assert models(sends) == [None]


@pytest.mark.parametrize("first", ["q0", "[error] q0"], ids=["answered", "failed"])
def test_a_conversation_already_open_stays_on_the_usual_model(mocker, sends, first):
    use(mocker, 0.10)
    conv_id = ask(first)
    use(mocker, 0.95)
    ask("q1", conv_id)

    assert models(sends) == [None, None]
    assert "model_notice" not in [kind for kind, _ in thread(conv_id)]


def test_at_the_limit_the_fallback_plays_with_its_own_model(mocker, sends):
    use(mocker, 0.95)
    mocker.patch("web.runner.is_limited", side_effect=lambda backend: backend == "cli")

    assert "model_notice" not in [kind for kind, _ in thread(ask("q0"))]
    assert models(sends) == [None]


def test_the_notice_is_never_told_to_an_engine_that_catches_up(mocker, sends, tmp_path):
    use(mocker, 0.90)
    conv_id = ask("q0")
    question = store.start_turn(conv_id, "q1").id
    mocker.patch("web.runner.session_sync").get_session_path.return_value = tmp_path / "absent.jsonl"

    history = prepare_turn(conv_id, "cli", question).history

    assert history == [
        {"role": "user", "content": "q0"},
        {"role": "assistant", "content": "Réponse factice : q0"},
    ]


def test_the_page_is_told_of_the_notice_before_the_engine_starts(mocker, sends):
    use(mocker, 0.90)
    notify = mocker.patch.object(TaskRunner, "notify", autospec=True)
    sends.side_effect = lambda **_: (
        pytest.fail("the engine started unannounced") if not notify.called else mocker.DEFAULT
    )

    ask("q0")

    assert sends.call_count == 1


def test_a_turn_stopped_while_its_model_is_chosen_starts_no_engine_and_shows_no_notice(mocker, sends):
    use(mocker, 0.90)
    conv_id = store.create_conversation(user_id="alice@example.com").id
    store.submit_turn(conv_id, store.start_turn(conv_id, "q0").id, "q0")
    running = Running(store.take_turn("w"))

    def stopped_meanwhile(conv_id, engine):
        store.close_turn(conv_id, "stopped", note="*Interrompu.*")
        running.revoked = True
        return open_on_busy_model(conv_id, engine)

    mocker.patch("web.runner.open_on_busy_model", side_effect=stopped_meanwhile)

    asyncio.run(TaskRunner()._run_turn(running))

    sends.assert_not_called()
    assert thread(conv_id) == [("user", "q0"), ("assistant", "\n\n*Interrompu.*\n\n")]


@pytest.mark.parametrize("failure", [RuntimeError("panne"), None], ids=["raised", "silent"])
def test_a_first_turn_that_wrote_nothing_can_be_asked_again(mocker, sends, failure):
    async def nothing(**_):
        if failure:
            raise failure
        return
        yield

    use(mocker, 0.90)
    sends.side_effect = nothing

    conv_id = ask("q0")

    assert [kind for kind, _ in thread(conv_id)] == ["user", "model_notice", "assistant"]
    assert store.left_unanswered(conv_id)


@pytest.fixture
def limited(mocker, sends):
    """Le moteur principal refuse chaque tour à sa limite d'usage ; rend les tours joués par le secours."""
    engines = {"cli": FakeBackend(), "cli-ollama": FakeBackend()}
    mocker.patch("web.runner.get_agent", side_effect=engines.get)
    refuse = engines["cli"].send_message
    mocker.patch.object(engines["cli"], "send_message", lambda **turn: refuse(**{**turn, "message": "[limit]"}))
    return mocker.spy(engines["cli-ollama"], "send_message")


def test_a_first_turn_that_moves_to_the_fallback_says_who_answers_then_who_will(mocker, limited):
    use(mocker, 0.99)

    conv_id = ask("q0")

    assert thread(conv_id) == [
        ("user", "q0"),
        ("model_notice", REROUTED_BUSY_MODEL_NOTICE),
        ("assistant", "Réponse factice : q0"),
    ]
    assert models(limited) == [None]
    assert store.get_engine_state(conv_id, "cli")["model"] == "sonnet"


@pytest.mark.parametrize("step", ["prepare_turn", "store.rewrite_model_notice"])
def test_a_turn_stopped_on_its_way_to_the_fallback_starts_no_engine_and_tells_the_limit(mocker, limited, step):
    use(mocker, 0.99)
    conv_id = store.create_conversation(user_id="alice@example.com").id
    store.submit_turn(conv_id, store.start_turn(conv_id, "q0").id, "q0")
    running = Running(store.take_turn("w"))
    real = {"prepare_turn": prepare_turn, "store.rewrite_model_notice": store.rewrite_model_notice}[step]

    def stopped_meanwhile(*args):
        if step != "prepare_turn" or args[1] == "cli-ollama":
            store.close_turn(conv_id, "stopped", note="*Interrompu.*")
            running.revoked = True
        return real(*args)

    mocker.patch(f"web.runner.{step}", side_effect=stopped_meanwhile)

    asyncio.run(TaskRunner()._run_turn(running))

    limited.assert_not_called()
    assert thread(conv_id) == [
        ("user", "q0"),
        ("model_notice", REROUTED_BUSY_MODEL_NOTICE),
        ("assistant", "\n\n*Interrompu.*\n\n"),
    ]


def test_a_first_turn_played_again_that_reaches_the_limit_says_so_in_its_notice(mocker, limited):
    use(mocker, 0.90)
    conv_id = store.create_conversation(user_id="alice@example.com").id
    question = store.start_turn(conv_id, "q0").id
    open_on_busy_model(conv_id, prepare_turn(conv_id, "cli", question))
    store.close_turn(conv_id, "shutdown")
    store.restart_turn(conv_id, question, "alice@example.com")
    store.submit_turn(conv_id, question, "q0")

    asyncio.run(TaskRunner()._run_turn(Running(store.take_turn("w"))))

    assert thread(conv_id)[1] == ("model_notice", REROUTED_BUSY_MODEL_NOTICE)
    assert limited.call_count == 1


def test_a_later_turn_that_reaches_the_limit_leaves_the_notice_as_it_was(mocker, limited):
    use(mocker, 0.90)
    conv_id = store.create_conversation(user_id="alice@example.com").id
    question = store.start_turn(conv_id, "q0").id
    open_on_busy_model(conv_id, prepare_turn(conv_id, "cli", question))
    store.close_turn(conv_id, "stopped")

    ask("q1", conv_id)

    assert ("model_notice", BUSY_MODEL_NOTICE) in thread(conv_id)
    assert limited.call_count == 1
