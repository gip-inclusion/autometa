"""Tests specific to the cli-mistral backend."""

from datetime import datetime, timezone

import pytest

from web.agents.cli import CLIBackend
from web.agents.cli_mistral import CLIMistralBackend


def make_backend(mocker, key="mistral-key"):
    mocker.patch("web.config.MISTRAL_API_KEY", key)
    mocker.patch("web.config.MISTRAL_MODEL", "mistral-test")
    return CLIMistralBackend()


def outcome(**fields):
    blank = dict.fromkeys(("usage_limit_reset", "transient_error", "memory_kill", "killed"))
    return blank | {"exit_code": 1, "stderr": "bruit", "last_events": []} | fields


def test_a_missing_key_is_said_at_startup(mocker):
    with pytest.raises(ValueError, match="MISTRAL_API_KEY"):
        make_backend(mocker, key="")


def test_the_cli_talks_to_the_translator_and_never_sees_the_key(mocker, monkeypatch):
    monkeypatch.setenv("MISTRAL_API_KEY", "mistral-key")
    mocker.patch("web.config.MISTRAL_CONTEXT_TOKENS", 1_000_000)
    env = make_backend(mocker)._build_env()

    assert "mistral-key" not in env.values()
    assert env["ANTHROPIC_BASE_URL"].startswith("http://127.0.0.1:")
    assert env["ANTHROPIC_AUTH_TOKEN"]
    assert env["ANTHROPIC_API_KEY"] == ""
    assert {env[f"ANTHROPIC_DEFAULT_{family}_MODEL"] for family in ("OPUS", "SONNET", "HAIKU")} == {"mistral-test"}
    assert env["CLAUDE_CODE_MAX_CONTEXT_TOKENS"] == "1000000"
    assert env["ENABLE_TOOL_SEARCH"] == "false"


def test_the_other_engines_do_not_receive_the_mistral_key_either(monkeypatch):
    monkeypatch.setenv("MISTRAL_API_KEY", "mistral-key")

    assert "MISTRAL_API_KEY" not in CLIBackend()._build_env()


def test_the_cli_runs_the_configured_model_without_web_search(mocker):
    args = make_backend(mocker)._extra_cmd_args()

    assert args[args.index("--model") + 1] == "mistral-test"
    assert args[args.index("--disallowedTools") + 1] == "WebSearch"
    assert "PreCompact" in args[args.index("--settings") + 1]


@pytest.mark.parametrize(
    "text, limited",
    [
        ('API Error: Request rejected (429) · Mistral: {"message":"Rate limit exceeded"}', True),
        ('API Error: 429 {"type":"error"}', True),
        ("API Error: 500 Mistral: 429 lignes", False),
        ("Le journal contient « API Error: 429 ».", False),
    ],
)
def test_a_429_that_outlives_the_retries_of_the_cli_is_a_limit_of_one_minute(mocker, text, limited):
    reset = make_backend(mocker)._usage_limit_reset(text)

    assert (reset is not None) is limited
    if limited:
        assert 50 < (reset - datetime.now(timezone.utc)).total_seconds() <= 60


@pytest.mark.parametrize(
    "fields, shown",
    [
        ({"transient_error": "API Error: 503 Mistral"}, "L'API de Mistral est momentanément indisponible"),
        ({"last_events": ["assistant: Failed to authenticate. API Error: 401 Mistral"]}, "MISTRAL_API_KEY"),
        ({}, "Process exited with code 1: bruit"),
        ({"last_events": ["tool_result: API Error: 401 dans un log"]}, "Process exited with code 1: bruit"),
        ({"last_events": ["assistant: API Error: 401"], "memory_kill": 1 << 30}, "1024 Mio"),
    ],
)
def test_a_failure_names_mistral(mocker, fields, shown):
    assert shown in make_backend(mocker)._failure_message(outcome(**fields)).content
