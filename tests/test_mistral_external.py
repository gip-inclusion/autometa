"""Parcours réel contre l'API de Mistral. Requiert MISTRAL_API_KEY et Postgres. Aucune CI ne l'exécute."""

import asyncio
import uuid

import pytest
from PIL import Image, ImageDraw, ImageFont

from web import config
from web.agents import get_agent
from web.llm import mistral_generate

pytestmark = [
    pytest.mark.external,
    pytest.mark.skipif(not config.MISTRAL_API_KEY, reason="MISTRAL_API_KEY absent"),
]


def play(prompt, conversation=None, session=None):
    async def collect():
        turn = get_agent("cli-mistral").send_message(
            conversation or str(uuid.uuid4()), prompt, [], session_id=session or str(uuid.uuid4())
        )
        return [message async for message in turn]

    return asyncio.run(collect())


def said(messages):
    return " ".join(str(m.content) for m in messages if m.type == "assistant")


def test_mistral_calls_a_tool_then_resumes(_db, tmp_path, mocker):
    target = tmp_path / "secret.txt"
    target.write_text("Le mot secret est ANANAS-4712.\n")
    mocker.patch.object(config, "ADDITIONAL_DIRS", [*config.ADDITIONAL_DIRS, str(tmp_path)])
    conversation, session = str(uuid.uuid4()), str(uuid.uuid4())

    first = play(f"Lis {target} et dis-moi le mot secret.", conversation, session)
    assert any(m.type == "tool_use" for m in first)

    second = play("Répète le mot secret, sans relire le fichier.", conversation, session)
    assert "ANANAS-4712" in said(second)


def test_mistral_sees_a_picture_read_by_the_cli(_db, tmp_path, mocker):
    picture = Image.new("RGB", (400, 120), "white")
    ImageDraw.Draw(picture).text((30, 30), "4712", fill="black", font=ImageFont.load_default(60))
    picture.save(tmp_path / "nombre.png")
    mocker.patch.object(config, "ADDITIONAL_DIRS", [*config.ADDITIONAL_DIRS, str(tmp_path)])

    answer = play(f"Lis l'image {tmp_path / 'nombre.png'} avec Read : quel nombre y est écrit ?")

    assert "4712" in said(answer)


def test_a_short_prompt_gets_a_text():
    assert mistral_generate("Réponds par le seul mot : bonjour", max_tokens=50, timeout=60)
