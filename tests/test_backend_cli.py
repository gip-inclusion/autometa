"""Tests specific to the CLI backend."""

import asyncio
import concurrent.futures
import json
import subprocess
import threading

import pytest

from web import config
from web.agents.cli import CLIBackend
from web.agents.cli_ollama import CLIOllamaBackend
from web.environment import Environment


class FakeStream:
    async def readline(self):
        return b""


class FakeProc:
    pid = 123
    returncode = 0
    stdout = FakeStream()
    stderr = FakeStream()

    async def wait(self):
        return 0


def patch_cli(mocker, tmp_path, *, env=Environment.DEV, allowed_tools="", session_path=None) -> dict:
    """Run the CLI backend against a process that exits at once; the returned dict receives its command line."""
    captured = {}

    async def fake_exec(*args, **kwargs):
        captured["cmd"] = list(args)
        return FakeProc()

    mocker.patch("web.agents.cli.asyncio.create_subprocess_exec", side_effect=fake_exec)
    mocker.patch("web.agents.cli.session_sync.get_session_path", return_value=session_path or tmp_path / "absent.jsonl")
    mocker.patch("web.agents.cli.session_sync.upload_session")
    mocker.patch("web.agents.cli.build_system_prompt", return_value="")
    mocker.patch("web.agents.cli.config.ADDITIONAL_DIRS", [])
    mocker.patch("web.agents.cli.config.ENV", env)
    mocker.patch("web.agents.cli.config.ALLOWED_TOOLS", allowed_tools)
    mocker.patch("web.agents.cli.config.CLAUDE_CLI", "claude")
    mocker.patch("web.agents.cli.config.BASE_DIR", str(tmp_path))
    return captured


def run_turn(backend=None, **kwargs) -> None:
    async def consume():
        async for _ in (backend or CLIBackend()).send_message("c1", **kwargs):
            pass

    asyncio.run(consume())


def test_build_env_removes_api_key(mocker):
    backend = CLIBackend()
    mocker.patch.dict("os.environ", {"ANTHROPIC_API_KEY": "sk-secret", "HOME": "/x"}, clear=True)
    env = backend._build_env()

    assert "ANTHROPIC_API_KEY" not in env
    assert env["HOME"] == "/x"


def relay_settings(mocker, pct: int) -> dict:
    """The settings the primary engine gives the CLI when the relay threshold is `pct`."""
    mocker.patch.object(config, "CONTEXT_RELAY_PCT", pct)
    option, settings = CLIBackend()._extra_cmd_args()
    assert option == "--settings"
    return json.loads(settings)


@pytest.mark.parametrize(
    ("pct", "expected"),
    [(30, {"CLAUDE_AUTOCOMPACT_PCT_OVERRIDE": "30"}), (0, {})],
    ids=["seuil", "éteint"],
)
def test_the_relay_threshold_is_given_to_the_cli_only_when_set(mocker, pct, expected):
    assert relay_settings(mocker, pct)["env"] == expected


def test_the_summary_hook_prints_what_a_resumed_conversation_must_keep(mocker):
    hook = relay_settings(mocker, 30)["hooks"]["PreCompact"][0]

    said = subprocess.run(hook["hooks"][0]["command"], shell=True, capture_output=True, text=True, check=True).stdout

    assert hook["matcher"] == "auto"
    assert "requêtes SQL" in said
    # Au-delà, le CLI coupe les consignes d'un hook.
    assert len(said) < 10_000


@pytest.mark.parametrize("backend", [CLIBackend, CLIOllamaBackend])
def test_a_resumed_conversation_gets_the_instructions_and_the_person_of_this_turn(mocker, tmp_path, backend):
    session_file = tmp_path / "sess.jsonl"
    session_file.write_text("{}")
    captured = patch_cli(mocker, tmp_path, session_path=session_file)
    mocker.patch("web.agents.cli.build_system_prompt", return_value="Consignes du jour")
    mocker.patch("web.agents.cli.store.list_titles_before", return_value=[])

    run_turn(backend(), message="bonjour", history=[], session_id="sess", user_email="second@example.com")

    cmd = captured["cmd"]
    assert "--resume" in cmd
    assert cmd[cmd.index("--system-prompt-snapshot") + 1] == "off"
    assert cmd[cmd.index("--system-prompt") + 1] == "Consignes du jour"
    assert "second@example.com" in cmd[cmd.index("--append-system-prompt") + 1]


@pytest.mark.parametrize("resumed", [False, True])
def test_the_model_of_a_conversation_is_named_on_every_turn(mocker, tmp_path, resumed):
    session_file = tmp_path / "sess.jsonl"
    if resumed:
        session_file.write_text("{}")
    captured = patch_cli(mocker, tmp_path, session_path=session_file)

    run_turn(message="bonjour", history=[], session_id="sess", model="sonnet")

    cmd = captured["cmd"]
    assert cmd[cmd.index("--model") + 1] == "sonnet"
    assert ("--resume" in cmd) is resumed


def test_without_a_model_of_its_own_a_conversation_follows_the_environment(mocker, tmp_path):
    captured = patch_cli(mocker, tmp_path)

    run_turn(message="bonjour", history=[])

    assert "--model" not in captured["cmd"]


def test_dash_prompt_is_passed_after_double_dash_on_resume(mocker, tmp_path):
    """A '-'-leading prompt must be passed after '--' so the CLI keeps it positional."""
    session_file = tmp_path / "sess.jsonl"
    session_file.write_text("{}")
    captured = patch_cli(mocker, tmp_path, session_path=session_file)

    run_turn(message="- une question", history=[], session_id="sess")

    cmd = captured["cmd"]
    assert cmd[-3:] == ["-p", "--", "- une question"], cmd


@pytest.mark.parametrize(
    ("env_value", "expects_skip"),
    [(Environment.PROD, True), (Environment.STAGING, True), (Environment.REVIEW, True), (Environment.DEV, False)],
)
def test_skip_permissions_on_servers_only(mocker, tmp_path, env_value, expects_skip):
    captured = patch_cli(mocker, tmp_path, env=env_value, allowed_tools="Bash")

    run_turn(message="hello", history=[])

    cmd = captured["cmd"]
    assert ("--dangerously-skip-permissions" in cmd) is expects_skip
    assert ("--allowedTools" in cmd) is not expects_skip


# AskUserQuestion never renders in the autometa UI, so app-started agents (CLIBackend)
# always block it — on servers and dev alike, regardless of the skip-permissions gating.
@pytest.mark.parametrize("env_value", [Environment.PROD, Environment.DEV])
def test_app_agents_always_block_askuserquestion(mocker, env_value):
    mocker.patch.object(config, "ENV", env_value)
    mocker.patch.object(config, "ALLOWED_TOOLS", "Read,Bash(python:*)")
    mocker.patch.object(config, "DISALLOWED_TOOLS", "AskUserQuestion")
    args = CLIBackend()._tool_permission_args()

    assert args[-2:] == ["--disallowedTools", "AskUserQuestion"]


def run_turn_watching_the_upload(mocker, tmp_path) -> dict:
    """Run one turn whose session upload checks that the event loop still answers, and log when each part ends."""
    session_file = tmp_path / "sess.jsonl"
    session_file.write_text("{}")
    patch_cli(mocker, tmp_path, session_path=session_file)
    state = {"loop_free": False, "events": []}

    def upload(session_id):
        # Why: a coroutine submitted from here only runs if the loop is not stuck inside this very call.
        probe = asyncio.run_coroutine_threadsafe(asyncio.sleep(0), state["loop"])
        state["loop_free"] = bool(concurrent.futures.wait([probe], timeout=1).done)
        state["events"].append("session uploaded")

    mocker.patch("web.agents.cli.session_sync.upload_session", side_effect=upload)

    async def turn():
        state["loop"] = asyncio.get_running_loop()
        async for _ in CLIBackend().send_message("c1", "hello", [], session_id="sess"):
            pass
        state["events"].append("turn ended")

    asyncio.run(turn())
    return state


def test_session_upload_leaves_the_event_loop_free(mocker, tmp_path):
    assert run_turn_watching_the_upload(mocker, tmp_path)["loop_free"]


def test_turn_ends_only_after_its_session_is_uploaded(mocker, tmp_path):
    assert run_turn_watching_the_upload(mocker, tmp_path)["events"] == ["session uploaded", "turn ended"]


class OpenStream:
    """Une sortie d'erreur que garde ouverte un petit-fils du CLI : la lecture n'en finit jamais."""

    async def readline(self):
        await asyncio.Event().wait()


def test_a_turn_ends_even_when_a_child_of_the_cli_keeps_its_stderr_open(mocker, tmp_path):
    patch_cli(mocker, tmp_path)
    process = FakeProc()
    process.stderr = OpenStream()
    mocker.patch("web.agents.cli.asyncio.create_subprocess_exec", return_value=process)
    mocker.patch("web.agents.cli.STOP_GRACE_SECONDS", 0.05)

    async def turn():
        async with asyncio.timeout(5):
            return [event async for event in CLIBackend().send_message("c1", "hello", [], session_id="sess")]

    assert asyncio.run(turn()) == []


class LinesStream:
    """La sortie d'un CLI qui écrit ces événements puis s'arrête."""

    def __init__(self, *events):
        self.lines = [json.dumps(event).encode() + b"\n" for event in events]

    async def readline(self):
        return self.lines.pop(0) if self.lines else b""


USAGE_EVENT = {"type": "rate_limit_event", "rate_limit_info": {"unifiedWindows": {}}}
ANSWER_EVENT = {"type": "assistant", "message": {"content": [{"type": "text", "text": "bonjour"}]}}


def answer_after_usage(mocker, tmp_path, backend, on_answer) -> None:
    """Joue un tour dont le CLI annonce l'usage du compte avant de répondre."""
    patch_cli(mocker, tmp_path)
    process = FakeProc()
    process.stdout = LinesStream(USAGE_EVENT, ANSWER_EVENT)
    mocker.patch("web.agents.cli.asyncio.create_subprocess_exec", return_value=process)

    async def turn():
        async for event in backend.send_message("c1", "hello", []):
            if event.type == "assistant":
                on_answer(event.content)

    asyncio.run(turn())


@pytest.mark.parametrize("backend, recorded", [(CLIBackend, True), (CLIOllamaBackend, False)])
def test_only_the_claude_engine_records_its_usage(mocker, tmp_path, backend, recorded):
    record = mocker.patch("web.agents.cli.engine_limits.record_usage")

    answers = []

    answer_after_usage(mocker, tmp_path, backend(), answers.append)

    assert answers == ["bonjour"]
    assert record.mock_calls == ([mocker.call(USAGE_EVENT)] if recorded else [])


def test_a_turn_does_not_wait_for_its_usage_to_be_recorded(mocker, tmp_path):
    answered = threading.Event()
    waited = []
    mocker.patch("web.agents.cli.engine_limits.record_usage", side_effect=lambda _: waited.append(answered.wait(5)))

    answer_after_usage(mocker, tmp_path, CLIBackend(), lambda _: answered.set())

    assert waited == [True]
