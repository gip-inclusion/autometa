"""Anthropic Messages API in front of Mistral's chat completions, for the Claude CLI."""

import contextlib
import hashlib
import json
import logging
import re
import secrets
import socket
import threading
import uuid
from collections.abc import AsyncIterator
from functools import cached_property

import httpx
import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.routing import Route

from web import config

logger = logging.getLogger(__name__)

STOP_REASONS = {"stop": "end_turn", "tool_calls": "tool_use", "length": "max_tokens", "model_length": "max_tokens"}
ERROR_TYPES = {
    401: "authentication_error",
    403: "permission_error",
    404: "not_found_error",
    413: "request_too_large",
    429: "rate_limit_error",
}


class CutStreamError(Exception):
    """Mistral's answer stopped before its end."""


def mistral_tool_id(anthropic_id: str) -> str:
    # Why: Mistral only accepts ids of 9 alphanumeric characters; a session started elsewhere carries longer ones.
    if re.fullmatch(r"[A-Za-z0-9]{9}", anthropic_id):
        return anthropic_id
    return hashlib.sha256(anthropic_id.encode()).hexdigest()[:9]


def filled_blocks(content: str | list[dict] | None) -> list[dict]:
    blocks = [{"type": "text", "text": content}] if isinstance(content, str) else content or []
    return [block for block in blocks if block["type"] != "text" or block["text"]]


def mistral_content(blocks: list[dict]) -> str | list[dict]:
    """The blocks as one text, or as a list of parts when they hold a picture."""
    parts = []
    for block in blocks:
        if block["type"] == "image" and block["source"]["type"] == "base64":
            source = block["source"]
            parts.append({"type": "image_url", "image_url": f"data:{source['media_type']};base64,{source['data']}"})
            continue
        # Why: a PDF is not passed on; the model must know it has not seen it.
        text = block["text"] if block["type"] == "text" else f"[{block['type']} non transmis au modèle]"
        if parts and parts[-1]["type"] == "text":
            parts[-1]["text"] += f"\n\n{text}"
        else:
            parts.append({"type": "text", "text": text})
    return parts[0]["text"] if len(parts) == 1 and parts[0]["type"] == "text" else parts


def assistant_message(blocks: list[dict]) -> dict:
    content, calls = [], []
    for block in blocks:
        if block["type"] == "thinking" and block["thinking"]:
            content.append({"type": "thinking", "thinking": [{"type": "text", "text": block["thinking"]}]})
        elif block["type"] == "text" and block["text"]:
            content.append({"type": "text", "text": block["text"]})
        elif block["type"] == "tool_use":
            function = {"name": block["name"], "arguments": json.dumps(block["input"], ensure_ascii=False)}
            calls.append({"id": mistral_tool_id(block["id"]), "type": "function", "function": function})
    return {"role": "assistant", "content": content or ""} | ({"tool_calls": calls} if calls else {})


def mistral_messages(body: dict) -> list[dict]:
    system = filled_blocks(body.get("system"))
    messages = [{"role": "system", "content": system}] if system else []
    for message in body["messages"]:
        blocks = filled_blocks(message["content"])
        if message["role"] == "assistant":
            answer = assistant_message(blocks)
            # Why: a stopped turn can leave an empty answer, which Mistral refuses.
            if answer["content"] or "tool_calls" in answer:
                messages.append(answer)
            continue
        for block in blocks:
            if block["type"] == "tool_result":
                messages.append({
                    "role": "tool",
                    "tool_call_id": mistral_tool_id(block["tool_use_id"]),
                    "content": filled_blocks(block.get("content")) or filled_blocks("(vide)"),
                })
        said = [block for block in blocks if block["type"] != "tool_result"]
        if not said:
            continue
        # Why: Mistral may refuse a user message right after a tool message, where the CLI puts its reminders.
        if messages and messages[-1]["role"] == "tool":
            messages[-1]["content"] += said
        else:
            messages.append({"role": message["role"], "content": said})
    return [m if m["role"] == "assistant" else m | {"content": mistral_content(m["content"])} for m in messages]


def mistral_request(body: dict) -> dict:
    messages = mistral_messages(body)
    first_question = next((m["content"] for m in messages if m["role"] == "user"), "")
    request = {
        # Why: a subagent can name a Claude model of its own, which Mistral does not serve.
        "model": config.MISTRAL_MODEL,
        "messages": messages,
        "max_tokens": body["max_tokens"],
        "stream": True,
        "stream_options": {"include_usage": True},
        # Why: Mistral reuses its cache between requests of the same key; the first question is what a conversation keeps.
        "prompt_cache_key": hashlib.sha256(json.dumps(first_question).encode()).hexdigest()[:40],
    }
    # Why: a tool without a schema runs on Anthropic's servers, Mistral has no equivalent.
    if tools := [tool for tool in body.get("tools") or [] if "input_schema" in tool]:
        request["tools"] = [
            {
                "type": "function",
                "function": {
                    "name": tool["name"],
                    "description": tool.get("description", ""),
                    "parameters": tool["input_schema"],
                },
            }
            for tool in tools
        ]
        choice = (body.get("tool_choice") or {}).get("type")
        request["tool_choice"] = choice if choice in ("any", "none") else "auto"
    return request


def answer_parts(content: str | list[dict] | None) -> list[tuple[str, str]]:
    """The (kind, text) pairs of a Mistral content, whose kind is "text" or "thinking"."""
    if isinstance(content, str):
        return [("text", content)] if content else []
    parts = []
    for part in content or []:
        if part["type"] == "text":
            parts.append(("text", part["text"]))
        elif part["type"] == "thinking":
            parts.append(("thinking", "".join(piece.get("text", "") for piece in part["thinking"])))
    return [(kind, text) for kind, text in parts if text]


def anthropic_usage(usage: dict) -> dict:
    cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0
    return {
        "input_tokens": usage.get("prompt_tokens", 0) - cached,
        "cache_read_input_tokens": cached,
        "output_tokens": usage.get("completion_tokens", 0),
    }


async def anthropic_events(lines: AsyncIterator[str]) -> AsyncIterator[dict]:
    """Translates the lines of a Mistral stream; raises CutStreamError if it has no proper end."""
    yield {
        "type": "message_start",
        "message": {
            "id": f"msg_{uuid.uuid4().hex}",
            "type": "message",
            "role": "assistant",
            "model": config.MISTRAL_MODEL,
            "content": [],
            "stop_reason": None,
            "stop_sequence": None,
            "usage": anthropic_usage({}),
        },
    }
    usage, finish, index, current, calls = {}, None, -1, None, {}
    async for line in lines:
        if not line.startswith("data: ") or line == "data: [DONE]":
            continue
        chunk = json.loads(line.removeprefix("data: "))
        usage = chunk.get("usage") or usage
        for choice in chunk.get("choices") or []:
            delta = choice.get("delta") or {}
            for kind, text in answer_parts(delta.get("content")):
                if kind != current:
                    if current:
                        yield {"type": "content_block_stop", "index": index}
                    index, current = index + 1, kind
                    block = {"type": kind, kind: ""} | ({"signature": ""} if kind == "thinking" else {})
                    yield {"type": "content_block_start", "index": index, "content_block": block}
                yield {"type": "content_block_delta", "index": index, "delta": {"type": f"{kind}_delta", kind: text}}
            for call in delta.get("tool_calls") or []:
                function = call["function"]
                slot = calls.setdefault(call.get("index", call.get("id")), {"id": "", "name": "", "arguments": ""})
                # Why: only the first piece of a call carries its id and its name.
                slot["id"] = slot["id"] or call.get("id") or ""
                slot["name"] = slot["name"] or function.get("name") or ""
                slot["arguments"] += function.get("arguments") or ""
                # Why: calls are sent once complete; without a sign of life the CLI would give up on a long one.
                yield {"type": "ping"}
            finish = choice.get("finish_reason") or finish
    if current:
        yield {"type": "content_block_stop", "index": index}
    # Why: before the tool calls, so that a cut one is not played; at the length limit it is, and the CLI refuses it.
    if finish not in STOP_REASONS:
        raise CutStreamError(f"Mistral cut its answer (finish_reason={finish})")
    for slot in calls.values():
        index += 1
        block = {"type": "tool_use", "id": slot["id"], "name": slot["name"], "input": {}}
        yield {"type": "content_block_start", "index": index, "content_block": block}
        delta = {"type": "input_json_delta", "partial_json": slot["arguments"] or "{}"}
        yield {"type": "content_block_delta", "index": index, "delta": delta}
        yield {"type": "content_block_stop", "index": index}
    tokens = anthropic_usage(usage)
    logger.info("agent.mistral.usage", extra={f"mistral.{name}": count for name, count in tokens.items()})
    yield {
        "type": "message_delta",
        "delta": {"stop_reason": STOP_REASONS[finish], "stop_sequence": None},
        "usage": tokens,
    }
    yield {"type": "message_stop"}


async def anthropic_message(events: AsyncIterator[dict]) -> dict:
    """The same answer in one piece, for a request that did not ask for a stream."""
    message, blocks = {}, []
    async for event in events:
        if event["type"] == "message_start":
            message = event["message"]
        elif event["type"] == "content_block_start":
            blocks.append(event["content_block"])
        elif event["type"] == "content_block_delta":
            kind = event["delta"]["type"]
            if kind == "input_json_delta":
                blocks[-1]["input"] = json.loads(event["delta"]["partial_json"])
            else:
                field = kind.removesuffix("_delta")
                blocks[-1][field] += event["delta"][field]
        elif event["type"] == "message_delta":
            message |= event["delta"] | {"usage": event["usage"]}
    return message | {"content": blocks}


def error_body(status: int, message: str) -> dict:
    kind = ERROR_TYPES.get(status, "api_error" if status >= 500 else "invalid_request_error")
    return {"type": "error", "error": {"type": kind, "message": message}}


def refusal_reason(answer: bytes) -> str:
    """What Mistral says of the error, without the values it quotes: they can be the user's words."""
    try:
        reason = json.loads(answer)
    except ValueError:
        return "réponse illisible"
    while isinstance(reason, dict):
        reason = reason.get("message") or reason.get("detail")
    if isinstance(reason, list):
        reason = " ; ".join(f"{problem.get('loc')} {problem.get('msg')}" for problem in reason)
    return str(reason)[:500]


async def server_sent(upstream: httpx.Response) -> AsyncIterator[str]:
    async with contextlib.aclosing(upstream):
        try:
            async for event in anthropic_events(upstream.aiter_lines()):
                yield f"event: {event['type']}\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"
        except (httpx.RequestError, CutStreamError, json.JSONDecodeError) as error:
            logger.warning("Mistral stream interrupted: %r", error)
            yield f"event: error\ndata: {json.dumps(error_body(502, f'Mistral: {error}'))}\n\n"


async def create_message(request: Request) -> Response:
    if not is_authorized(request):
        return JSONResponse(error_body(401, "Unknown translator token"), 401)
    body = await request.json()
    client: httpx.AsyncClient = request.state.client
    call = client.build_request(
        "POST",
        f"{config.MISTRAL_BASE_URL}/v1/chat/completions",
        json=mistral_request(body),
        headers={"Authorization": f"Bearer {config.MISTRAL_API_KEY}"},
    )
    try:
        upstream = await client.send(call, stream=True)
        if upstream.is_error:
            async with contextlib.aclosing(upstream):
                reason = refusal_reason(await upstream.aread())
            logger.warning("Mistral answered %s: %s", upstream.status_code, reason)
            # Why: no retry here, the CLI has its own; without this header it retries a refused key for minutes.
            refused = upstream.is_client_error and upstream.status_code not in (408, 429)
            headers = {"x-should-retry": "false"} if refused else {}
            if wait := upstream.headers.get("retry-after"):
                headers["retry-after"] = wait
            return JSONResponse(error_body(upstream.status_code, f"Mistral: {reason}"), upstream.status_code, headers)
        if body.get("stream"):
            return StreamingResponse(server_sent(upstream), media_type="text/event-stream")
        async with contextlib.aclosing(upstream):
            return JSONResponse(await anthropic_message(anthropic_events(upstream.aiter_lines())))
    except (httpx.RequestError, CutStreamError, json.JSONDecodeError) as error:
        logger.warning("Mistral unreachable or cut: %r", error)
        return JSONResponse(error_body(502, f"Mistral: {error!r}"), 502)


async def count_tokens(request: Request) -> Response:
    if not is_authorized(request):
        return JSONResponse(error_body(401, "Unknown translator token"), 401)
    # Why: Mistral does not count tokens ahead of a call; about 4 characters each is enough for the CLI's estimates.
    return JSONResponse({"input_tokens": len(await request.body()) // 4})


def is_authorized(request: Request) -> bool:
    expected = f"Bearer {request.app.state.token}"
    return secrets.compare_digest(request.headers.get("authorization", "").encode(), expected.encode())


@contextlib.asynccontextmanager
async def lifespan(app: Starlette) -> AsyncIterator[dict]:
    # Why: a long prompt can take minutes before its first token.
    async with httpx.AsyncClient(timeout=httpx.Timeout(300, connect=10)) as client:
        yield {"client": client}


def create_app(token: str) -> Starlette:
    app = Starlette(
        routes=[
            Route("/v1/messages", create_message, methods=["POST"]),
            Route("/v1/messages/count_tokens", count_tokens, methods=["POST"]),
        ],
        lifespan=lifespan,
    )
    app.state.token = token
    return app


class MistralTranslator:
    """The translator of this process, started on first use on a free port of the loopback."""

    def __init__(self):
        # Why: any program of the machine can reach the port; the token keeps the Mistral key for this process's agents.
        self.token = secrets.token_urlsafe(32)

    @cached_property
    def base_url(self) -> str:
        # Why: bound here, the port accepts connections before the server's thread is ready to answer them.
        listener = socket.create_server(("127.0.0.1", 0))
        settings = uvicorn.Config(create_app(self.token), log_config=None)
        # Why: a thread of its own, as uvicorn takes over the signals of the process when run from the main one.
        threading.Thread(
            target=uvicorn.Server(settings).run,
            kwargs={"sockets": [listener]},
            daemon=True,
            name="mistral-translator",
        ).start()
        return f"http://127.0.0.1:{listener.getsockname()[1]}"
