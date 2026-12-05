from __future__ import annotations

import json
from typing import Any, Iterator

import requests
from requests.adapters import HTTPAdapter
from dotenv import load_dotenv

from agent_runtime_utils import clean_answer_text
from token_usage import record_token_usage

load_dotenv()

# One pooled session keeps the TLS connection to OpenAI open between calls. A plain
# requests.post() opens a new connection (DNS + TCP + TLS, roughly 100-300 ms) every time,
# and a voice turn makes several calls.
_SESSION = requests.Session()
_SESSION.mount("https://", HTTPAdapter(pool_connections=4, pool_maxsize=16))


class OpenAIService:
    def create_embeddings(
        self,
        *,
        api_key: str,
        model: str,
        inputs: list[str],
        dimensions: int | None = None,
    ) -> list[list[float]]:
        if not inputs:
            return []

        body: dict[str, Any] = {
            "model": model,
            "input": inputs,
            "encoding_format": "float",
        }
        if dimensions and model.startswith("text-embedding-3"):
            body["dimensions"] = dimensions

        response = _SESSION.post(
            "https://api.openai.com/v1/embeddings",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json=body,
            timeout=60,
        )
        try:
            data = response.json()
        except Exception:
            data = {"raw": response.text[:2000]}

        if not response.ok:
            message = data.get("error", {}).get("message") if isinstance(data.get("error"), dict) else None
            raise RuntimeError(message or f"OpenAI embeddings request failed with status {response.status_code}.")

        record_token_usage(
            response_id=None,
            model=data.get("model") or model,
            usage=data.get("usage"),
        )

        embeddings_by_index: dict[int, list[float]] = {}
        for item in data.get("data", []) or []:
            index = item.get("index")
            embedding = item.get("embedding")
            if isinstance(index, int) and isinstance(embedding, list):
                embeddings_by_index[index] = [float(value) for value in embedding]

        embeddings = [embeddings_by_index[index] for index in range(len(inputs)) if index in embeddings_by_index]
        if len(embeddings) != len(inputs):
            raise RuntimeError("OpenAI embeddings response did not include all requested vectors.")
        return embeddings

    def call_text(
        self,
        *,
        api_key: str,
        model: str,
        instructions: str,
        input_messages: list[dict[str, Any]],
        max_output_tokens: int,
    ) -> str:
        print(f"OpenAI request model: {model}")
        response = _SESSION.post(
            "https://api.openai.com/v1/responses",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json={
                "model": model,
                "instructions": instructions,
                "input": input_messages,
                "max_output_tokens": max_output_tokens,
            },
            timeout=45,
        )
        try:
            data = response.json()
        except Exception:
            data = {"raw": response.text[:2000]}

        if not response.ok:
            message = data.get("error", {}).get("message") if isinstance(data.get("error"), dict) else None
            raise RuntimeError(message or f"OpenAI request failed with status {response.status_code}.")

        record_token_usage(
            response_id=data.get("id"),
            model=data.get("model") or model,
            usage=data.get("usage"),
        )

        output_text = data.get("output_text")
        if output_text:
            return clean_answer_text(output_text)

        parts: list[str] = []
        for item in data.get("output", []) or []:
            for content in item.get("content", []) or []:
                if content.get("type") in {"output_text", "text"}:
                    parts.append(content.get("text") or "")
        answer = clean_answer_text("\n".join(parts))
        if not answer:
            raise RuntimeError("OpenAI response did not include text output.")
        return answer

    def stream_text(
        self,
        *,
        api_key: str,
        model: str,
        instructions: str,
        input_messages: list[dict[str, Any]],
        max_output_tokens: int,
    ) -> Iterator[str]:
        """Yield the answer in small pieces as the model writes it (Responses API streaming).

        The first piece arrives in a few hundred milliseconds, so speech can start before the
        whole answer exists. Token usage is recorded when the stream completes.
        """
        print(f"OpenAI streaming request model: {model}")
        response = _SESSION.post(
            "https://api.openai.com/v1/responses",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
                "Accept": "text/event-stream",
            },
            json={
                "model": model,
                "instructions": instructions,
                "input": input_messages,
                "max_output_tokens": max_output_tokens,
                "stream": True,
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
                message = data.get("error", {}).get("message") if isinstance(data.get("error"), dict) else None
                raise RuntimeError(message or f"OpenAI request failed with status {response.status_code}.")
            produced = False
            for raw in response.iter_lines(decode_unicode=False):
                if not raw or not raw.startswith(b"data:"):
                    continue
                payload = raw[5:].strip()
                if not payload or payload == b"[DONE]":
                    continue
                try:
                    event = json.loads(payload.decode("utf-8"))
                except ValueError:
                    continue
                kind = event.get("type")
                if kind == "response.output_text.delta":
                    delta = event.get("delta") or ""
                    if delta:
                        produced = True
                        yield delta
                elif kind == "response.completed":
                    done = event.get("response") or {}
                    record_token_usage(
                        response_id=done.get("id"),
                        model=done.get("model") or model,
                        usage=done.get("usage"),
                    )
                elif kind in {"response.failed", "error"}:
                    detail = (event.get("response") or {}).get("error") or event.get("error") or {}
                    message = detail.get("message") if isinstance(detail, dict) else str(detail)
                    raise RuntimeError(message or "OpenAI stream failed.")
            if not produced:
                raise RuntimeError("OpenAI response did not include text output.")
        finally:
            response.close()


openai_service = OpenAIService()
