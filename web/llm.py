"""Backend-agnostic LLM helpers for short prompts (titles, tags, etc.)."""

from __future__ import annotations

import logging

import httpx

from web import config
from web.agents.mistral_translator import answer_parts
from web.engine_limits import backend_is_limited
from web.llm_call import llm_call
from web.llm_errors import LLMError

logger = logging.getLogger(__name__)

__all__ = ["LLMError", "generate_text", "get_llm_backend", "mistral_generate", "ollama_generate"]


def get_llm_backend() -> str:
    backend = (config.LLM_BACKEND or config.AGENT_BACKEND).lower()
    return backend


def generate_text(
    prompt: str,
    *,
    model: str | None = None,
    max_tokens: int = 100,
    temperature: float = 0.2,
    timeout: float | None = None,
) -> str:
    backend = get_llm_backend()

    # Why: sans ce garde-fou, chaque nouvelle conversation d'une fenêtre de limite consomme la
    # série complète de retries du CLI (~174 s) pour un résultat toujours vide.
    if backend_is_limited(backend):
        if not config.AGENT_FALLBACK_BACKEND:
            raise LLMError(f"Backend {backend} limité — prompt court abandonné")
        # Why: le modèle demandé est celui du moteur limité, que le secours ne connaît pas.
        backend, model = config.AGENT_FALLBACK_BACKEND, None

    if backend in ("ollama", "cli-ollama"):
        return ollama_generate(
            prompt,
            model=model or config.OLLAMA_MODEL,
            max_tokens=max_tokens,
            temperature=temperature,
            timeout=timeout,
        )

    if backend == "cli-mistral":
        # Why: callers name the Claude model of the short prompts, which Mistral does not serve.
        return mistral_generate(prompt, max_tokens=max_tokens, temperature=temperature, timeout=timeout or 60.0)

    if backend == "cli":
        return llm_call(prompt, model=model, timeout=timeout if timeout is not None else 60.0)

    if backend == "fake":
        return "Conversation factice"

    raise LLMError(f"Unsupported LLM backend: {backend}")


def ollama_generate(
    prompt: str,
    *,
    model: str,
    max_tokens: int,
    temperature: float,
    timeout: float | None,
) -> str:
    base_url = config.OLLAMA_BASE_URL.rstrip("/")
    url = f"{base_url}/api/generate"
    timeout = timeout if timeout is not None else config.OLLAMA_REQUEST_TIMEOUT

    payload = {
        "model": model,
        "prompt": prompt,
        "stream": False,
        "options": {
            "temperature": temperature,
            "num_predict": max_tokens,
        },
    }

    try:
        # Why: une instance locale ignore le jeton ; Ollama Cloud répond 401 sans lui.
        headers = {"Authorization": f"Bearer {config.OLLAMA_API_KEY}"} if config.OLLAMA_API_KEY else {}
        response = httpx.post(url, json=payload, headers=headers, timeout=timeout)
        response.raise_for_status()
        data = response.json()
        text = data.get("response", "")
        return text.strip()
    except httpx.RequestError as exc:
        raise LLMError(f"Ollama request failed: {exc}") from exc
    except httpx.HTTPStatusError as exc:
        raise LLMError(f"Ollama request failed: {exc}") from exc


def mistral_generate(prompt: str, *, max_tokens: int, temperature: float, timeout: float) -> str:
    if not config.MISTRAL_API_KEY:
        raise LLMError("MISTRAL_API_KEY absent")
    payload = {
        "model": config.MISTRAL_MODEL,
        "messages": [{"role": "user", "content": prompt}],
        # Why: the model thinks before it answers, and its thoughts count towards the limit.
        "max_tokens": max_tokens + 4000,
        "temperature": temperature,
    }
    try:
        response = httpx.post(
            f"{config.MISTRAL_BASE_URL}/v1/chat/completions",
            json=payload,
            headers={"Authorization": f"Bearer {config.MISTRAL_API_KEY}"},
            timeout=timeout,
        )
        response.raise_for_status()
    except (httpx.RequestError, httpx.HTTPStatusError) as exc:
        raise LLMError(f"Mistral request failed: {exc}") from exc
    content = response.json()["choices"][0]["message"]["content"]
    text = "".join(text for kind, text in answer_parts(content) if kind == "text").strip()
    if not text:
        raise LLMError("Mistral answered without any text")
    return text
