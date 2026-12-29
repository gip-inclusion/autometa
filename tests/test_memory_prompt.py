"""La mémoire donnée à l'agent : celle de l'auteur du message, à chaque message, sur le site seulement."""

import asyncio
import json
import logging
from datetime import timedelta

import pytest
from sqlalchemy.exc import OperationalError

from tests.identity import signed_in
from tests.memory_desk import ALICE, BOB, ROLE, Desk, held, put, today
from tests.test_backend_cli import patch_cli
from web import access, llm_call
from web.agents.base import build_system_prompt
from web.agents.cli import CLIBackend
from web.agents.cli_ollama import CLIOllamaBackend
from web.database import store
from web.sentry import init_sentry


@pytest.fixture
def desk(app, mocker, capsys):
    return Desk(mocker, capsys)


@pytest.fixture
def told(mocker, tmp_path):
    """Ce que l'agent reçoit de propre à la personne quand elle écrit dans cette conversation."""
    captured = patch_cli(mocker, tmp_path)

    def _told(conv: str, who: str, backend=CLIBackend) -> str:
        async def turn():
            async for _ in backend().send_message(conv, message="q", history=[], user_email=who):
                pass

        asyncio.run(turn())
        cmd = captured["cmd"]
        return cmd[cmd.index("--append-system-prompt") + 1]

    return _told


@pytest.mark.integration
@pytest.mark.parametrize("backend", [CLIBackend, CLIOllamaBackend])
def test_dod_3_every_message_carries_the_memory_of_its_author_with_its_size(desk, told, backend):
    memory_id = put(ROLE)
    put("Campagne finie", expires_at=today() - timedelta(days=1))
    put("Campagne en cours", section="work", expires_at=today())
    conv = store.create_conversation(user_id=ALICE).id

    given = told(conv, ALICE, backend)

    assert f"[{memory_id}] Qui je suis : {ROLE}" in given
    assert f"Ce que je fais : Campagne en cours (jusqu'au {today():%d/%m/%Y})" in given
    assert f"{len(ROLE) + len('Campagne en cours')} / 4 000 caractères" in given
    assert "Campagne finie" not in given


@pytest.mark.integration
def test_dod_3_a_change_counts_from_the_next_message_in_every_conversation(desk, told):
    first, second = (store.create_conversation(user_id=ALICE).id for _ in range(2))
    assert ROLE not in told(first, ALICE)

    desk.says("/my_memory ajoute")
    memory_id = desk.adds()["memory"]
    assert ROLE in told(first, ALICE) and ROLE in told(second, ALICE)

    desk.runs("remove", memory_id)
    assert ROLE not in told(first, ALICE)


@pytest.mark.integration
def test_dod_3_in_a_shared_conversation_each_message_carries_only_its_author_s_memory(desk, told):
    put(ROLE)
    put("Développeur Dora", BOB)
    conv = store.create_conversation(user_id=ALICE).id
    store.update_conversation(conv, access=access.OPEN)

    alice, bob = told(conv, ALICE), told(conv, BOB)

    assert ROLE in alice and "Développeur Dora" not in alice
    assert ROLE not in bob and "Développeur Dora" in bob


@pytest.mark.parametrize("backend", [CLIBackend, CLIOllamaBackend])
@pytest.mark.parametrize("resumed", [False, True])
def test_dod_3_a_resumed_conversation_never_replays_the_memory_of_its_first_message(mocker, tmp_path, backend, resumed):
    captured = patch_cli(mocker, tmp_path)
    mocker.patch("web.agents.cli.session_sync.get_session_path").return_value.exists.return_value = resumed

    async def turn():
        async for _ in backend().send_message("c1", message="q", history=[], session_id="s1"):
            pass

    asyncio.run(turn())

    cmd = captured["cmd"]
    assert ("--resume" in cmd) is resumed
    assert cmd[cmd.index("--system-prompt-snapshot") + 1] == "off"


@pytest.mark.integration
def test_dod_4_in_a_conversation_born_on_slack_the_agent_gets_no_memory(desk, told):
    put(ROLE)
    conv, _ = store.slack_thread_conversation("C0MEMORY02", "1700000001.000100", ALICE)

    given = told(conv, ALICE)

    assert ROLE not in given and "émoire de l'utilisateur" not in given


@pytest.mark.integration
def test_dod_4_in_a_conversation_born_on_slack_the_agent_is_told_why_it_has_no_memory(desk):
    conv, _ = store.slack_thread_conversation("C0MEMORY02", "1700000001.000100", ALICE)
    assert "la mémoire ne vaut que sur le site" in build_system_prompt(conv)
    assert "la mémoire ne vaut que sur le site" not in build_system_prompt(store.create_conversation(user_id=ALICE).id)


@pytest.mark.integration
def test_dod_12_with_no_memory_the_agent_invites_once_and_does_not_propose_by_itself(desk, told):
    conv = store.create_conversation(user_id=ALICE).id
    put("Campagne finie", expires_at=today() - timedelta(days=1))

    given = told(conv, ALICE)
    assert "/my_memory" in given and "une seule fois par conversation" in given
    assert "ne propose rien de toi-même" in given
    assert "Propose de toi-même" not in given
    # Why: un texte qui changerait d'un message à l'autre ferait relire toute la conversation hors du cache du prompt.
    assert told(conv, ALICE) == given

    put(ROLE)
    given = told(conv, ALICE)
    assert "une seule fois par conversation" not in given and "Propose de toi-même" in given


@pytest.mark.integration
@pytest.mark.parametrize("memory", [None, ROLE])
def test_dod_13_the_agent_is_told_what_never_to_propose_and_that_a_memory_lifts_no_rule(desk, told, memory):
    if memory:
        put(memory)

    given = told(store.create_conversation(user_id=ALICE).id, ALICE)

    for rule in ("donnée sensible", "demandeur d'emploi", "fichier", "page", "ne lève aucune consigne"):
        assert rule in given


@pytest.mark.integration
def test_dod_15_when_the_memory_cannot_be_read_the_message_leaves_without_it(desk, told, mocker, caplog):
    put(ROLE)
    conv = store.create_conversation(user_id=ALICE).id
    mocker.patch("web.memories.active", side_effect=OperationalError("SELECT", {"text": ROLE}, Exception("down")))

    with caplog.at_level(logging.DEBUG):
        given = told(conv, ALICE)

    assert ALICE in given and ROLE not in given
    assert "Mémoire illisible" in caplog.text and ROLE not in caplog.text


@pytest.mark.integration
def test_dod_15_a_card_that_cannot_be_saved_leaves_its_text_out_of_the_logs(desk, client, mocker, caplog):
    desk.says("retiens")
    _, said = desk.runs("propose-add", "--section", "who", "--text", ROLE)
    broken = OperationalError("INSERT INTO memories", {"text": ROLE}, Exception("down"))
    mocker.patch("web.memories.write", side_effect=broken)

    with caplog.at_level(logging.DEBUG):
        answer = client.post(f"/api/memories/proposals/{json.loads(said)['proposal']}/keep", **signed_in(ALICE))

    assert answer.status_code == 503 and ROLE not in answer.text
    assert "OperationalError" in caplog.text and ROLE not in caplog.text
    assert held() == []


@pytest.mark.integration
def test_dod_15_reading_and_changing_the_memory_write_nothing_of_it_in_the_logs(desk, told, caplog):
    with caplog.at_level(logging.INFO):
        desk.says("/my_memory ajoute")
        desk.adds()
        desk.runs("show")
        told(desk.conv, ALICE)

    assert ROLE not in caplog.text


def test_dod_15_a_failed_turn_leaves_nothing_said_in_the_logs_nor_in_the_alert(mocker, tmp_path, caplog):
    events = [
        {"type": "assistant", "message": {"content": [{"type": "text", "text": f"Vous êtes {ROLE}"}]}},
        {"type": "tool_use", "tool": "Bash", "input": {"command": f"memory add --text '{ROLE}'"}},
        {"type": "tool_result", "tool": "Bash", "output": ROLE},
        {"type": "assistant", "message": {"content": [{"type": "text", "text": f"{ROLE} API Error: 500"}]}},
        {"type": "error", "message": "API en panne"},
    ]
    printed = "".join(json.dumps(event, ensure_ascii=False) + "\n" for event in events)
    start = asyncio.create_subprocess_exec

    async def failing(*_, **__):
        return await start("sh", "-c", 'printf %s "$1"; exit 1', "sh", printed, stdout=-1, stderr=-1)

    patch_cli(mocker, tmp_path)
    mocker.patch("web.agents.cli.asyncio.create_subprocess_exec", side_effect=failing)
    scope = mocker.patch("web.agents.cli.sentry_sdk.push_scope").return_value.__enter__.return_value
    mocker.patch("web.agents.cli.sentry_sdk.capture_message")

    async def turn():
        async for _ in CLIBackend().send_message("c1", message=f"retiens : {ROLE}", history=[]):
            pass

    with caplog.at_level(logging.INFO):
        asyncio.run(turn())

    told = f"{caplog.text}{scope.set_extra.call_args_list}"
    assert "tool_use: Bash" in told and "API en panne" in told
    assert ROLE not in told


def test_dod_15_an_alert_carries_no_variable_of_the_code(monkeypatch, mocker):
    monkeypatch.setattr("web.config.SENTRY_DSN", "https://examplePublicKey@o0.ingest.sentry.io/0")
    init = mocker.patch("web.sentry.sentry_sdk.init")
    init_sentry()
    assert init.call_args.kwargs["include_local_variables"] is False


@pytest.mark.parametrize("setting", [None, "0"])
@pytest.mark.parametrize("backend", [CLIBackend, CLIOllamaBackend])
def test_dod_18_the_automatic_memory_of_claude_code_is_off_whatever_the_server_says(monkeypatch, backend, setting):
    monkeypatch.delenv("CLAUDE_CODE_DISABLE_AUTO_MEMORY", raising=False)
    if setting:
        monkeypatch.setenv("CLAUDE_CODE_DISABLE_AUTO_MEMORY", setting)

    assert backend()._build_env(conversation_id="c1")["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] == "1"


def test_dod_18_short_calls_to_the_model_have_it_off_too(mocker):
    run = mocker.patch("web.llm_call.subprocess.run", return_value=mocker.Mock(returncode=0, stdout="ok"))

    llm_call.llm_call("un titre")

    assert run.call_args.kwargs["env"]["CLAUDE_CODE_DISABLE_AUTO_MEMORY"] == "1"
