"""Parcours réel contre l'API de Mistral. Requiert MISTRAL_API_KEY. Aucune CI ne l'exécute."""

import asyncio
import uuid

import pytest

from web import config
from web.agents import get_agent
from web.llm import mistral_generate

pytestmark = [
    pytest.mark.external,
    pytest.mark.skipif(not config.MISTRAL_API_KEY, reason="MISTRAL_API_KEY absent"),
]


def test_mistral_calls_a_tool_then_resumes(tmp_path, mocker):
    target = tmp_path / "secret.txt"
    target.write_text("Le mot secret est ANANAS-4712.\n")
    mocker.patch.object(config, "ADDITIONAL_DIRS", [*config.ADDITIONAL_DIRS, str(tmp_path)])
    conversation, session = str(uuid.uuid4()), str(uuid.uuid4())

    async def play(prompt):
        return [m async for m in get_agent("cli-mistral").send_message(conversation, prompt, [], session_id=session)]

    first = asyncio.run(play(f"Lis {target} et dis-moi le mot secret."))
    assert any(m.type == "tool_use" for m in first)

    second = asyncio.run(play("Répète le mot secret, sans relire le fichier."))
    assert "ANANAS-4712" in " ".join(str(m.content) for m in second if m.type == "assistant")


def test_a_short_prompt_gets_a_text():
    assert mistral_generate("Réponds par le seul mot : bonjour", max_tokens=50, temperature=0.2, timeout=60)
