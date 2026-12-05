"""Streamed text answers from Gemini (REST, no extra SDK).

Gemini is much better than gpt-4o-mini at spoken Sinhala and Sinhala-English mixing, so the voice
screen can use it for the answer while OpenAI still provides the search embeddings.
"""
from __future__ import annotations

import json
import os
from typing import Any, Iterator

import requests
from requests.adapters import HTTPAdapter

from token_usage import record_token_usage

GENAI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
DEFAULT_CHAT_MODEL = "gemini-3.5-flash-lite"

_SESSION = requests.Session()
_SESSION.mount("https://", HTTPAdapter(pool_connections=2, pool_maxsize=8))


def api_key() -> str:
    return (os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or "").strip()


def chat_model() -> str:
    return os.getenv("GEMINI_CHAT_MODEL", "").strip() or DEFAULT_CHAT_MODEL


def voice_provider() -> str:
    """"gemini" or "openai": which model writes voice answers (VOICE_LLM_PROVIDER, default openai)."""
    value = os.getenv("VOICE_LLM_PROVIDER", "").strip().lower()
    return "gemini" if value == "gemini" and api_key() else "openai"


def _contents(input_messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for message in input_messages:
        text = str(message.get("content") or "")
        if not text:
            continue
        role = "model" if message.get("role") == "assistant" else "user"
        if not items and role == "model":
            continue  # Gemini wants the conversation to start with the user
        if items and items[-1]["role"] == role:
            items[-1]["parts"][0]["text"] += "\n\n" + text
            continue
        items.append({"role": role, "parts": [{"text": text}]})
    return items


def _generation_config(model: str, max_output_tokens: int, thinking: bool) -> dict[str, Any]:
    config: dict[str, Any] = {
        "maxOutputTokens": max_output_tokens,
        "temperature": float(os.getenv("GEMINI_CHAT_TEMPERATURE", "0.6") or 0.6),
    }
    if thinking:
        # Least hidden reasoning = lowest latency. Gemini 3 takes a level, Gemini 2.x a token budget.
        config["thinkingConfig"] = {"thinkingBudget": 0} if model.startswith("gemini-2") else {"thinkingLevel": "minimal"}
    return config


def stream_text(
    *,
    instructions: str,
    input_messages: list[dict[str, Any]],
    max_output_tokens: int,
    model: str | None = None,
) -> Iterator[str]:
    """Yield the answer in small pieces as Gemini writes it."""
    key = api_key()
    if not key:
        raise RuntimeError("GEMINI_API_KEY is not configured.")
    model = model or chat_model()
    contents = _contents(input_messages)
    if not contents:
        raise RuntimeError("Nothing to answer.")
    print(f"Gemini streaming request model: {model}", flush=True)

    for thinking in (True, False):
        response = _SESSION.post(
            f"{GENAI_BASE_URL}/models/{model}:streamGenerateContent",
            params={"alt": "sse"},
            headers={"x-goog-api-key": key, "Content-Type": "application/json"},
            json={
                "systemInstruction": {"parts": [{"text": instructions}]},
                "contents": contents,
                "generationConfig": _generation_config(model, max_output_tokens, thinking),
            },
            timeout=(10, 45),
            stream=True,
        )
        try:
            if not response.ok:
                try:
                    data = response.json()
                except Exception:
                    data = {}
                error = data.get("error") if isinstance(data, dict) else None
                message = (error or {}).get("message") if isinstance(error, dict) else None
                if thinking and response.status_code == 400 and "think" in (message or "").lower():
                    continue  # this model does not accept the thinking setting; retry without it
                raise RuntimeError(message or f"Gemini request failed with status {response.status_code}.")
            produced = False
            usage = None
            block_reason = None
            for raw in response.iter_lines(decode_unicode=False):
                if not raw or not raw.startswith(b"data:"):
                    continue
                payload = raw[5:].strip()
                if not payload:
                    continue
                try:
                    event = json.loads(payload.decode("utf-8"))
                except ValueError:
                    continue
                if event.get("usageMetadata"):
                    usage = event["usageMetadata"]
                block_reason = (event.get("promptFeedback") or {}).get("blockReason") or block_reason
                for candidate in event.get("candidates") or []:
                    for part in (candidate.get("content") or {}).get("parts") or []:
                        text = part.get("text")
                        if text and not part.get("thought"):
                            produced = True
                            yield text
            if usage:
                record_token_usage(
                    response_id=None,
                    model=model,
                    usage={
                        "input_tokens": usage.get("promptTokenCount"),
                        "output_tokens": (usage.get("candidatesTokenCount") or 0) + (usage.get("thoughtsTokenCount") or 0),
                        "total_tokens": usage.get("totalTokenCount"),
                    },
                )
            if not produced:
                raise RuntimeError(f"Gemini returned no text{f' (blocked: {block_reason})' if block_reason else ''}.")
            return
        finally:
            response.close()
    raise RuntimeError("Gemini rejected the request.")
