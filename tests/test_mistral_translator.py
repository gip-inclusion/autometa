"""The translator between the Claude CLI and Mistral, against a fake Mistral."""

import json
from functools import partial

import httpx
import pytest
from starlette.testclient import TestClient

from web.agents import mistral_translator
from web.agents.mistral_translator import MistralTranslator, create_app, mistral_request, mistral_tool_id

USAGE = {"prompt_tokens": 1000, "completion_tokens": 20, "prompt_tokens_details": {"cached_tokens": 900}}
QUESTION = [{"role": "user", "content": "Bonjour"}]


PICTURE = {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "iVBORw0="}}
SENT_PICTURE = {"type": "image_url", "image_url": "data:image/png;base64,iVBORw0="}


def chunk(delta, finish=None, usage=None):
    return {"choices": [{"index": 0, "delta": delta, "finish_reason": finish}]} | ({"usage": usage} if usage else {})


def tool_delta(index, arguments, **identity):
    function = {"arguments": arguments} | ({"name": identity["name"]} if identity else {})
    return {"tool_calls": [{"index": index, "function": function} | ({"id": identity["id"]} if identity else {})]}


def thinking_delta(text):
    return {"content": [{"type": "thinking", "thinking": [{"type": "text", "text": text}]}]}


def ask(mocker, answer, *, stream=True, token="jeton", **body):
    """The translator's reply to one request, and the requests Mistral received."""
    received = []
    mocker.patch.object(mistral_translator.config, "MISTRAL_API_KEY", "mistral-key")

    def mistral(request):
        received.append(request)
        if isinstance(answer, Exception):
            raise answer
        if isinstance(answer, httpx.Response):
            return answer
        return httpx.Response(200, text="".join(f"data: {json.dumps(c)}\n\n" for c in answer) + "data: [DONE]\n\n")

    client = partial(httpx.AsyncClient, transport=httpx.MockTransport(mistral))
    mocker.patch.object(mistral_translator.httpx, "AsyncClient", client)
    with TestClient(create_app("jeton")) as cli:
        reply = cli.post(
            "/v1/messages",
            json={"model": "x", "max_tokens": 100, "messages": QUESTION, "stream": stream} | body,
            headers={"Authorization": f"Bearer {token}"},
        )
    return reply, received


def events(reply):
    return [json.loads(line.removeprefix("data: ")) for line in reply.text.splitlines() if line.startswith("data: ")]


def test_a_thought_then_a_text_stream_as_two_blocks(mocker):
    reply, _ = ask(
        mocker,
        [
            chunk(thinking_delta("Je ré")),
            chunk(thinking_delta("fléchis.")),
            chunk({"content": "Bon"}),
            chunk({"content": "jour."}, "stop", USAGE),
        ],
    )

    stream = events(reply)
    assert [e["type"] for e in stream] == [
        "message_start",
        "content_block_start",
        "content_block_delta",
        "content_block_delta",
        "content_block_stop",
        "content_block_start",
        "content_block_delta",
        "content_block_delta",
        "content_block_stop",
        "message_delta",
        "message_stop",
    ]
    assert stream[1]["content_block"] == {"type": "thinking", "thinking": "", "signature": ""}
    assert stream[6] == {"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": "Bon"}}
    assert stream[-2]["delta"]["stop_reason"] == "end_turn"
    assert stream[-2]["usage"] == {"input_tokens": 100, "cache_read_input_tokens": 900, "output_tokens": 20}


def test_tool_calls_cut_into_pieces_come_out_whole_and_apart(mocker):
    reply, _ = ask(
        mocker,
        [
            chunk({"content": "Je lis."}),
            chunk(tool_delta(0, '{"file_', id="aaaaaaaa1", name="Read")),
            chunk(tool_delta(0, 'path": "a.md"}')),
            chunk(tool_delta(1, "", id="aaaaaaaa2", name="Glob"), "tool_calls", USAGE),
        ],
        stream=False,
    )

    message = reply.json()
    assert message["stop_reason"] == "tool_use"
    assert message["content"] == [
        {"type": "text", "text": "Je lis."},
        {"type": "tool_use", "id": "aaaaaaaa1", "name": "Read", "input": {"file_path": "a.md"}},
        {"type": "tool_use", "id": "aaaaaaaa2", "name": "Glob", "input": {}},
    ]


def test_parallel_tool_calls_of_one_chunk_all_come_out(mocker):
    pieces = [tool_delta(i, f'{{"file_path": "{i}.md"}}', id=f"aaaaaaaa{i}", name="Read") for i in range(3)]
    together = {"tool_calls": [piece["tool_calls"][0] for piece in pieces]}
    reply, _ = ask(mocker, [chunk(together, "tool_calls", USAGE)])

    stream = events(reply)
    starts = [e for e in stream if e["type"] == "content_block_start"]
    inputs = [e["delta"]["partial_json"] for e in stream if e["type"] == "content_block_delta"]
    assert [(e["index"], e["content_block"]["id"]) for e in starts] == [(i, f"aaaaaaaa{i}") for i in range(3)]
    assert [json.loads(text) for text in inputs] == [{"file_path": f"{i}.md"} for i in range(3)]


@pytest.mark.parametrize("finish", [None, "error"])
def test_a_cut_stream_ends_in_an_error_and_plays_no_half_written_tool(mocker, finish):
    reply, _ = ask(mocker, [chunk(tool_delta(0, '{"command": "rm', id="aaaaaaaa1", name="Bash"), finish)])

    stream = events(reply)
    assert (stream[-1]["type"], stream[-1]["error"]["type"]) == ("error", "api_error")
    assert "message_stop" not in [e["type"] for e in stream]
    assert "tool_use" not in reply.text


def test_a_cut_answer_in_one_piece_is_a_502(mocker):
    reply, _ = ask(mocker, [chunk({"content": "début"})], stream=False)

    assert reply.status_code == 502


@pytest.mark.parametrize(
    "status, kind, retry",
    [
        (401, "authentication_error", "false"),
        (422, "invalid_request_error", "false"),
        (429, "rate_limit_error", None),
        (500, "api_error", None),
        (503, "api_error", None),
    ],
)
def test_an_error_of_mistral_keeps_its_status_and_only_a_refusal_is_final(mocker, status, kind, retry):
    reply, received = ask(mocker, httpx.Response(status, json={"detail": "refus"}, headers={"retry-after": "7"}))

    assert reply.status_code == status
    assert reply.json()["error"]["type"] == kind
    assert "refus" in reply.json()["error"]["message"]
    assert reply.headers["retry-after"] == "7"
    assert reply.headers.get("x-should-retry") == retry
    assert len(received) == 1


@pytest.mark.parametrize(
    "wrap", [lambda problems: {"detail": problems}, lambda problems: {"message": {"detail": problems}}]
)
def test_what_mistral_quotes_of_the_user_reaches_neither_the_cli_nor_the_log(mocker, caplog, wrap):
    problem = {"type": "string_type", "loc": ["body", "messages"], "msg": "Input should be a string", "input": "Jeanne"}
    reply, _ = ask(mocker, httpx.Response(422, json=wrap([problem])))

    assert "Input should be a string" in reply.json()["error"]["message"]
    assert "Input should be a string" in caplog.text
    assert "Jeanne" not in reply.text + caplog.text


@pytest.mark.parametrize("stream", [True, False])
def test_an_unreadable_answer_is_an_api_error(mocker, stream):
    reply, _ = ask(mocker, httpx.Response(200, text="data: {coupé\n\n"), stream=stream)

    last = events(reply)[-1] if stream else reply.json()
    assert last["error"]["type"] == "api_error"


def test_parallel_tool_calls_without_an_index_stay_apart(mocker):
    calls = [tool_delta(i, "{}", id=f"aaaaaaaa{i}", name="Read")["tool_calls"][0] for i in range(2)]
    unnumbered = [{key: value for key, value in call.items() if key != "index"} for call in calls]
    reply, _ = ask(mocker, [chunk({"tool_calls": unnumbered}, "tool_calls", USAGE)], stream=False)

    assert [block["id"] for block in reply.json()["content"]] == ["aaaaaaaa0", "aaaaaaaa1"]


def test_a_long_tool_call_gives_signs_of_life(mocker):
    reply, _ = ask(mocker, [chunk(tool_delta(0, "{}", id="aaaaaaaa1", name="Read"), "tool_calls", USAGE)])

    assert "ping" in [e["type"] for e in events(reply)]


def test_an_unreachable_mistral_is_a_502(mocker):
    reply, _ = ask(mocker, httpx.ConnectError("coupé"))

    assert (reply.status_code, reply.json()["error"]["type"]) == (502, "api_error")


@pytest.mark.parametrize("path", ["/v1/messages", "/v1/messages/count_tokens"])
@pytest.mark.parametrize("header", [{}, {"Authorization": "Bearer autre"}, {"Authorization": "Bearer é".encode()}])
def test_without_the_token_nothing_is_answered(path, header):
    with TestClient(create_app("jeton")) as stranger:
        assert stranger.post(path, json={}, headers=header).status_code == 401


def test_a_wrong_token_never_reaches_mistral(mocker):
    _, received = ask(mocker, [], token="autre")

    assert received == []


def test_the_request_carries_the_key_and_the_configured_model(mocker):
    mocker.patch.object(mistral_translator.config, "MISTRAL_MODEL", "mistral-5-flash")
    _, received = ask(mocker, [chunk({"content": "ok"}, "stop")], model="claude-haiku-4-5")

    assert received[0].headers["authorization"] == "Bearer mistral-key"
    assert json.loads(received[0].content)["model"] == "mistral-5-flash"
    assert json.loads(received[0].content)["max_tokens"] == 100


def test_a_resumed_conversation_is_replayed_in_mistral_terms():
    request = mistral_request({
        "max_tokens": 100,
        "system": [{"type": "text", "text": "Consignes"}],
        "messages": [
            {"role": "user", "content": [{"type": "text", "text": "Lis a.md"}]},
            {
                "role": "assistant",
                "content": [
                    {"type": "thinking", "thinking": "Voyons.", "signature": ""},
                    {"type": "tool_use", "id": "toolu_01ABCDEFGH", "name": "Read", "input": {"file_path": "é.md"}},
                    {"type": "tool_use", "id": "aaaaaaaa2", "name": "Read", "input": {}},
                ],
            },
            {
                "role": "user",
                "content": [
                    {"type": "tool_result", "tool_use_id": "toolu_01ABCDEFGH", "content": "du texte"},
                    {"type": "tool_result", "tool_use_id": "aaaaaaaa2", "content": [{"type": "document"}]},
                    {"type": "text", "text": "Rappel du CLI"},
                ],
            },
            {"role": "assistant", "content": [{"type": "text", "text": ""}]},
            {"role": "user", "content": "Et ensuite ?"},
        ],
    })

    first_id = mistral_tool_id("toolu_01ABCDEFGH")
    assert len(first_id) == 9
    assert request["messages"] == [
        {"role": "system", "content": "Consignes"},
        {"role": "user", "content": "Lis a.md"},
        {
            "role": "assistant",
            "content": [{"type": "thinking", "thinking": [{"type": "text", "text": "Voyons."}]}],
            "tool_calls": [
                {
                    "id": first_id,
                    "type": "function",
                    "function": {"name": "Read", "arguments": '{"file_path": "é.md"}'},
                },
                {"id": "aaaaaaaa2", "type": "function", "function": {"name": "Read", "arguments": "{}"}},
            ],
        },
        {"role": "tool", "tool_call_id": first_id, "content": "du texte"},
        {
            "role": "tool",
            "tool_call_id": "aaaaaaaa2",
            "content": "[document non transmis au modèle]\n\nRappel du CLI\n\nEt ensuite ?",
        },
    ]


@pytest.mark.parametrize(
    "blocks, sent",
    [
        ([PICTURE], [SENT_PICTURE]),
        (
            [{"type": "text", "text": "a"}, {"type": "text", "text": "b"}, PICTURE, {"type": "text", "text": "c"}],
            [{"type": "text", "text": "a\n\nb"}, SENT_PICTURE, {"type": "text", "text": "c"}],
        ),
        ([PICTURE, PICTURE], [SENT_PICTURE, SENT_PICTURE]),
        (
            [PICTURE, {"type": "image", "source": {"type": "url", "url": "https://example.org/a.png"}}],
            [SENT_PICTURE, {"type": "text", "text": "[image non transmis au modèle]"}],
        ),
    ],
    ids=["alone", "among-texts", "several", "by-address"],
)
def test_a_picture_reaches_the_model_from_the_user_and_from_a_tool(blocks, sent):
    result = {"type": "tool_result", "tool_use_id": "aaaaaaaa1", "content": blocks}
    request = mistral_request({
        "max_tokens": 1,
        "messages": [{"role": "user", "content": blocks}, {"role": "user", "content": [result]}],
    })

    assert request["messages"] == [
        {"role": "user", "content": sent},
        {"role": "tool", "tool_call_id": "aaaaaaaa1", "content": sent},
    ]


def test_a_reminder_after_a_picture_joins_the_tool_message():
    result = {"type": "tool_result", "tool_use_id": "aaaaaaaa1", "content": [PICTURE]}
    request = mistral_request({
        "max_tokens": 1,
        "messages": [{"role": "user", "content": [result, {"type": "text", "text": "Rappel du CLI"}]}],
    })

    assert [m["content"] for m in request["messages"]] == [[SENT_PICTURE, {"type": "text", "text": "Rappel du CLI"}]]


def test_the_cache_key_holds_through_a_conversation_and_differs_between_two():
    def key(*texts):
        return mistral_request({"max_tokens": 1, "messages": [{"role": "user", "content": t} for t in texts]})[
            "prompt_cache_key"
        ]

    assert key("a") == key("a", "b") != key("b")


@pytest.mark.parametrize("asked, sent", [(None, "auto"), ("any", "any"), ("none", "none"), ("tool", "auto")])
def test_only_the_tools_mistral_can_call_are_offered(asked, sent):
    request = mistral_request({
        "max_tokens": 1,
        "messages": QUESTION,
        "tools": [
            {"name": "Read", "description": "Lire", "input_schema": {"type": "object"}},
            {"type": "web_search_20250305", "name": "web_search"},
        ],
        "tool_choice": asked and {"type": asked},
    })

    assert request["tools"] == [
        {"type": "function", "function": {"name": "Read", "description": "Lire", "parameters": {"type": "object"}}}
    ]
    assert request["tool_choice"] == sent


def test_the_translator_listens_on_the_loopback_with_its_own_token():
    first, second = MistralTranslator(), MistralTranslator()

    assert first.base_url == first.base_url != second.base_url
    assert first.base_url.startswith("http://127.0.0.1:")
    assert first.token != second.token
    for token, status in ((first.token, 200), (second.token, 401)):
        reply = httpx.post(
            f"{first.base_url}/v1/messages/count_tokens",
            json={"messages": []},
            headers={"Authorization": f"Bearer {token}"},
            timeout=5,
        )
        assert reply.status_code == status
