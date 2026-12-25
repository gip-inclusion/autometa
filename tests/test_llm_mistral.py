"""Les prompts courts (titre, tags) sur Mistral."""

import httpx
import pytest

from web import llm
from web.llm_errors import LLMError


def reply_with(mocker, response, key="mistral-key"):
    mocker.patch.object(llm, "get_llm_backend", return_value="cli-mistral")
    mocker.patch.object(llm, "backend_is_limited", return_value=False)
    mocker.patch.object(llm.config, "MISTRAL_API_KEY", key)
    mocker.patch.object(llm.config, "MISTRAL_MODEL", "mistral-test")
    response.request = httpx.Request("POST", "https://api.mistral.ai")
    return mocker.patch.object(llm.httpx, "post", return_value=response)


def answer(content):
    return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})


@pytest.mark.parametrize(
    "content",
    [
        " Un titre\n",
        [
            {"type": "thinking", "thinking": [{"type": "text", "text": "Hum."}]},
            {"type": "text", "text": "Un titre"},
        ],
    ],
)
def test_the_title_is_the_text_without_the_thoughts(mocker, content):
    post = reply_with(mocker, answer(content))

    assert llm.generate_text("résume ceci", model="claude-haiku-4-5") == "Un titre"
    assert post.call_args.kwargs["json"]["model"] == "mistral-test"
    # Why: Mistral 5 refuses any temperature but 1.
    assert "temperature" not in post.call_args.kwargs["json"]
    assert post.call_args.kwargs["headers"] == {"Authorization": "Bearer mistral-key"}


@pytest.mark.parametrize(
    "response, key",
    [
        (httpx.Response(401, json={"detail": "Invalid API Key"}), "fausse"),
        (answer([]), "mistral-key"),
        (answer("Un titre"), ""),
    ],
    ids=["refused", "thoughts-only", "no-key"],
)
def test_a_failure_is_an_llm_error(mocker, response, key):
    reply_with(mocker, response, key)

    with pytest.raises(LLMError):
        llm.generate_text("résume ceci")
