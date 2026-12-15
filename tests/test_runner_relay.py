"""Le relais de contexte vu du runner : la page sait que le résumé s'écrit, l'exploitation sait comment il a fini."""

import asyncio
import json
import logging

import fakeredis.aioredis
import pytest

from web import runner
from web.agents.base import AgentMessage
from web.runner import EngineTurn, Running, TaskRunner
from web.stores.turns import Closed, Turn


def status(**raw) -> AgentMessage:
    return AgentMessage(type="system", content="status", raw={"type": "system", "subtype": "status", **raw})


STARTED = status(status="compacting", compact_output_chars=0)
BOUNDARY = AgentMessage(
    type="system",
    content="compact_boundary",
    raw={
        "subtype": "compact_boundary",
        "compact_metadata": {"trigger": "auto", "pre_tokens": 301000, "post_tokens": 9000, "duration_ms": 31000},
    },
)


def play(mocker, *events) -> list[tuple[str, str]]:
    """Joue un tour fait de ces événements ; rend le type et le texte de chaque message enregistré."""

    async def send_message(**kwargs):
        for event in events:
            yield AgentMessage(type=event.type, content=event.content, raw=dict(event.raw))

    fake_redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    mocker.patch("web.runner.config.AGENT_FALLBACK_BACKEND", "")
    mocker.patch("web.runner.get_redis", return_value=fake_redis)
    mocker.patch("web.runner._check_failure")
    mocker.patch("web.runner.uploads")
    store = mocker.patch.object(runner, "store")
    store.get_conversation.return_value = None
    store.close_turn.return_value = Closed(1)
    mocker.patch("web.runner.prepare_turn", return_value=EngineTurn("cli", "sess-1", [], 7))
    mocker.patch("web.runner.get_agent", return_value=mocker.MagicMock(send_message=send_message))
    asyncio.run(TaskRunner()._run_turn(Running(Turn(1, "c1", 7, "p", None))))
    return [call.args[1:] for call in store.add_message.call_args_list]


def test_the_start_and_the_end_of_a_summary_are_each_recorded_once_for_the_page(mocker):
    saved = play(
        mocker,
        STARTED,
        status(status="compacting", compact_output_chars=11170),
        status(status=None, compact_result="success"),
        BOUNDARY,
    )

    assert [(kind, json.loads(content)) for kind, content in saved] == [
        ("system", {"subtype": "status", "status": "compacting"}),
        ("system", {"subtype": "status", "status": None}),
    ]


def test_the_summary_is_announced_again_after_an_api_call_retried_in_the_middle_of_it(mocker):
    retry = AgentMessage(type="system", content="api_retry", raw={"subtype": "api_retry", "attempt": 1})

    saved = play(mocker, STARTED, retry, STARTED, status(status=None, compact_result="success"))

    assert [json.loads(content).get("status", "retry") for _, content in saved] == [
        "compacting",
        "retry",
        "compacting",
        None,
    ]


def test_a_status_that_is_not_about_a_summary_leaves_no_message(mocker):
    assert play(mocker, status(status="requesting"), status(status=None)) == []


def test_a_relay_is_logged_with_its_sizes_and_duration(mocker, caplog):
    with caplog.at_level(logging.INFO, logger="web.runner"):
        play(mocker, STARTED, status(status=None, compact_result="success"), BOUNDARY)

    (record,) = [r for r in caplog.records if r.message == "agent.context.relayed"]
    logged = {key: value for key, value in vars(record).items() if key.startswith(("session.", "agent."))}
    assert logged == {
        "session.id": "c1",
        "agent.backend": "cli",
        "agent.context_before": 301000,
        "agent.context_after": 9000,
        "agent.relay_duration": 31000,
    }


@pytest.mark.parametrize(("result", "warned"), [("failed", True), ("success", False)])
def test_a_failed_relay_is_a_warning_and_the_turn_goes_on(mocker, caplog, result, warned):
    saved = play(
        mocker,
        STARTED,
        status(status=None, compact_result=result),
        AgentMessage(type="assistant", content="Réponse"),
    )

    assert ("assistant", "Réponse") in saved
    failures = [vars(r)["agent.relay_result"] for r in caplog.records if r.message == "agent.context.relay_failed"]
    assert failures == ([result] if warned else [])
