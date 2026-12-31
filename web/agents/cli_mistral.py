"""CLI-Mistral backend — Claude Code CLI on a Mistral model, through a local translator."""

import re
from datetime import datetime, timedelta, timezone

from web import config

from .base import AgentMessage
from .cli import CLIBackend
from .mistral_translator import MistralTranslator

# Le CLI rend un 429 en « API Error: Request rejected (429) · … », ou en « API Error: 429 … » selon sa version.
RATE_LIMIT_RE = re.compile(r"API Error: (?:Request rejected \()?429\b")


class CLIMistralBackend(CLIBackend):
    """CLIBackend that routes through Mistral instead of Anthropic."""

    reports_claude_usage = False

    def __init__(self):
        if not config.MISTRAL_API_KEY:
            raise ValueError("Le moteur cli-mistral demande MISTRAL_API_KEY")
        super().__init__()
        self._translator = MistralTranslator()

    @property
    def model_label(self) -> str:
        return config.MISTRAL_MODEL

    def _build_env(self, **context) -> dict:
        env = super()._build_env(**context)
        env["ANTHROPIC_BASE_URL"] = self._translator.base_url
        env["ANTHROPIC_AUTH_TOKEN"] = self._translator.token
        env["ANTHROPIC_API_KEY"] = ""
        for family in ("OPUS", "SONNET", "HAIKU"):
            env[f"ANTHROPIC_DEFAULT_{family}_MODEL"] = config.MISTRAL_MODEL
        # Why: the CLI guesses the window of a model it does not know, and the guess changes with its version.
        env["CLAUDE_CODE_MAX_CONTEXT_TOKENS"] = str(config.MISTRAL_CONTEXT_TOKENS)
        # Why: the CLI hides rarely used tools behind references that only Anthropic's API expands.
        env["ENABLE_TOOL_SEARCH"] = "false"
        return env

    def _extra_cmd_args(self) -> list[str]:
        # Why: WebSearch runs on Anthropic's servers; here the model would make its results up.
        return [*super()._extra_cmd_args(), "--model", config.MISTRAL_MODEL, "--disallowedTools", "WebSearch"]

    def _usage_limit_reset(self, text: str) -> datetime | None:
        if not RATE_LIMIT_RE.match(text):
            return None
        # Why: Mistral counts by the second and by the minute (docs.mistral.ai/deployment/laplateforme/tier), and the
        # CLI has already spent its own retries.
        return datetime.now(timezone.utc) + timedelta(minutes=1)

    def _failure_message(self, outcome: dict) -> AgentMessage:
        message = super()._failure_message(outcome)
        if message.raw.get("transient"):
            message.content = "L'API de Mistral est momentanément indisponible. Réessayez dans quelques minutes."
        # Why: only what the CLI says itself; a tool may well have read a log that holds the same words.
        elif (
            message.type == "error"
            and not (outcome["memory_kill"] or outcome["killed"])
            and any(event.startswith("assistant:") and "API Error: 401" in event for event in outcome["last_events"])
        ):
            message.content = "Mistral refuse la clé d'API (MISTRAL_API_KEY) : elle est fausse ou expirée."
        return message
