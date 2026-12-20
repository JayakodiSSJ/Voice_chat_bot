"""Gemini Live: speech-to-speech voice conversations, opened by the browser directly with Google.

The backend never relays audio. It checks the agent and quota, creates a short-lived, single-use
token (so the Gemini API key never reaches the browser), and hands the browser the session setup:
model, male voice, the agent's instructions and the document-search tool. When the model needs
the agent's documents it calls ``search_documents``; the browser forwards that call to
/api/auth/voice/live/search and returns the results to Gemini.
"""
from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from typing import Any

import requests

from gemini_service import GENAI_BASE_URL, GeminiAPIError, _SESSION, _api_error, _gemini_api_error, _response_json

LIVE_MODEL_DEFAULT = "gemini-3.8-live"
LIVE_VOICE_DEFAULT = "Charon"  # male prebuilt voice (the Live API uses the TTS voices)
# Ephemeral tokens connect to the "Constrained" variant of the Live WebSocket endpoint.
LIVE_WS_URL_DEFAULT = (
    "wss://generativelanguage.googleapis.com/ws/"
    "google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContentConstrained"
)
AUTH_TOKENS_URL = f"{GENAI_BASE_URL}/auth_tokens"
SEARCH_TOOL_NAME = "search_documents"
INPUT_SAMPLE_RATE = 16000
OUTPUT_SAMPLE_RATE = 24000


def _env(name: str, default: str) -> str:
    return os.getenv(name, "").strip() or default


def api_key() -> str:
    return os.getenv("GEMINI_API_KEY", "").strip()


def live_enabled() -> bool:
    """Live mode is offered when a Gemini key is set, unless GEMINI_LIVE_ENABLED=false."""
    if os.getenv("GEMINI_LIVE_ENABLED", "").strip().lower() in {"0", "false", "no", "off"}:
        return False
    return bool(api_key())


def live_model() -> str:
    return _env("GEMINI_LIVE_MODEL", LIVE_MODEL_DEFAULT)


def live_voice() -> str:
    """GEMINI_LIVE_VOICE, else the speech voice when it is a prebuilt name, else Charon (male)."""
    configured = os.getenv("GEMINI_LIVE_VOICE", "").strip()
    if configured:
        return configured
    tts_voice = os.getenv("GEMINI_TTS_VOICE", "").strip()
    # A designed voice id (voice_...) is for the speech model; Live gets the prebuilt default.
    if tts_voice and not tts_voice.startswith(("voice_", "voicekey_")):
        return tts_voice
    return LIVE_VOICE_DEFAULT


def ws_url() -> str:
    return _env("GEMINI_LIVE_WS_URL", LIVE_WS_URL_DEFAULT)


def silence_ms() -> int:
    """How long a pause ends the person's turn (Google recommends 500-800 ms)."""
    try:
        value = int(os.getenv("GEMINI_LIVE_SILENCE_MS", "600"))
    except ValueError:
        return 600
    return min(max(value, 200), 2000)


def search_tool_declaration() -> dict[str, Any]:
    return {
        "name": SEARCH_TOOL_NAME,
        "description": (
            "Search this agent's own documents (its knowledge base). Use it before answering any question "
            "about the organisation, its products, services, prices, packages, people, courses, policies or "
            "anything else that could be in the documents."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "query": {
                    "type": "STRING",
                    "description": (
                        "The person's question as a short, complete English search query. Translate Sinhala or "
                        "Singlish into English; keep names, numbers and product terms unchanged."
                    ),
                }
            },
            "required": ["query"],
        },
        # Wait for the documents before speaking, so answers come from them (3.8 Live calls tools
        # asynchronously by default and would otherwise keep talking while the search runs).
        "behavior": "BLOCKING",
    }


LANGUAGE_RULES = {
    "en": "- The person chose English: always reply in casual, friendly English, even if they use a few Sinhala words.",
    "si": (
        "- The person chose Sinhala: always reply in friendly spoken Sinhala, keeping in English the words Sri "
        "Lankans normally say in English, even if they speak English."
    ),
}


def _history_block(history: list[dict[str, Any]] | None, max_turns: int = 12) -> list[str]:
    """Earlier turns of this chat, so a new live call remembers what was already discussed."""
    lines = []
    for item in (history or [])[-max_turns:]:
        if not isinstance(item, dict):
            continue
        role = item.get("role")
        text = " ".join(str(item.get("content") or item.get("text") or "").split())[:600]
        if role in {"user", "assistant"} and text:
            lines.append(f"{'Person' if role == 'user' else 'You'}: {text}")
    if not lines:
        return []
    return [
        "",
        "Conversation so far in this chat (earlier turns; use it to understand follow-ups and what the person "
        "already told you, not as evidence for facts, and do not repeat it back):",
        *lines,
    ]


def live_instructions(
    base_instructions: str,
    *,
    has_knowledge_base: bool,
    language: str | None,
    sinhala_rules: str | None = None,
    english_rules: str | None = None,
    history: list[dict[str, Any]] | None = None,
) -> str:
    """The agent's usual spoken-reply instructions, plus the rules of a live call.

    On Auto the model hears the language itself, so it gets the full spoken-Sinhala rules and the
    English rules up front (the standard voice mode only adds them once a turn's language is known).
    """
    rules = [
        "",
        "Live voice call rules:",
        "- This is a live, spoken phone-style call. You hear the person directly and your words are spoken aloud. "
        "Keep replies short (1-3 short sentences) and never use lists, markdown, emojis or symbols.",
        "- Detect the language of each thing the person says: English -> reply in casual, friendly English; Sinhala, "
        "Singlish or Sinhala mixed with English -> reply in friendly spoken Sinhala, keeping in English the words "
        "Sri Lankans normally say in English. Never use any other language (no Tamil, Hindi or others).",
        "- If the person interrupts you, stop and listen; then answer what they said.",
    ]
    if language in LANGUAGE_RULES:
        rules.append(LANGUAGE_RULES[language])
    else:
        if sinhala_rules:
            rules += ["", "When the person speaks Sinhala, Singlish or Sinhala mixed with English, follow these rules:", sinhala_rules]
        if english_rules:
            rules += ["", "When the person speaks English, follow these rules:", english_rules]
    if has_knowledge_base:
        rules += [
            f"- In this call the 'document context' is whatever the {SEARCH_TOOL_NAME} tool returns. Before answering "
            f"any substantive question, call {SEARCH_TOOL_NAME} and answer only from its results. Never answer such "
            "questions from memory or general knowledge.",
            "- Greetings, thanks and small talk need no search.",
            f"- If {SEARCH_TOOL_NAME} returns nothing relevant, say briefly that the assigned resources don't have "
            "that information, in the person's language.",
            "- Do not mention the tool, searching, documents' file names or source numbers unless asked.",
        ]
    else:
        rules.append(
            "- This agent has no documents assigned: answer greetings and small talk, and for anything else say that "
            "it is outside this agent's assigned resources."
        )
    rules += _history_block(history)
    return (base_instructions or "").rstrip() + "\n" + "\n".join(rules)


def build_setup(*, instructions: str, has_knowledge_base: bool) -> dict[str, Any]:
    """The first WebSocket message's "setup" body (camelCase, as the Live API expects)."""
    setup: dict[str, Any] = {
        "model": f"models/{live_model()}",
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": live_voice()}}},
        },
        "systemInstruction": {"parts": [{"text": instructions}]},
        "inputAudioTranscription": {},
        "outputAudioTranscription": {},
        "realtimeInputConfig": {"automaticActivityDetection": {"silenceDurationMs": silence_ms()}},
        # Long calls: older turns are summarised away instead of the session ending at the context limit.
        "contextWindowCompression": {"slidingWindow": {}},
        # Lets the browser reconnect (Google closes a connection after about 10 minutes) without losing the call.
        "sessionResumption": {},
    }
    if has_knowledge_base:
        setup["tools"] = [{"functionDeclarations": [search_tool_declaration()]}]
    return setup


def _rfc3339(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def create_session_token(*, model: str | None = None) -> dict[str, Any]:
    """A single-use token for one Live connection: it must be used within a minute and expires
    after 30 minutes. Locked to the Live model when Google accepts the constraint."""
    key = api_key()
    if not key:
        raise RuntimeError("GEMINI_API_KEY is not configured.")
    now = datetime.now(timezone.utc)
    body: dict[str, Any] = {
        "uses": 1,
        "expireTime": _rfc3339(now + timedelta(minutes=30)),
        "newSessionExpireTime": _rfc3339(now + timedelta(minutes=1)),
        "liveConnectConstraints": {"model": f"models/{model or live_model()}"},
    }

    def request_token(payload):
        return _SESSION.post(
            AUTH_TOKENS_URL,
            headers={"x-goog-api-key": key, "Content-Type": "application/json"},
            json=payload,
            timeout=15,
        )

    response = request_token(body)
    data = _response_json(response)
    if not response.ok and response.status_code == 400:
        # The model constraint was not accepted: a plain single-use, short-lived token still works.
        print(f"WARN Gemini Live token constraint rejected ({_api_error(data, 'status 400')}); retrying without it.", flush=True)
        body.pop("liveConnectConstraints", None)
        response = request_token(body)
        data = _response_json(response)
    if not response.ok:
        raise _gemini_api_error(response, data, f"Gemini Live token request failed with status {response.status_code}.")
    token = data.get("name") or (data.get("token") or {}).get("name") if isinstance(data, dict) else None
    if not token:
        raise RuntimeError("Gemini did not return a Live session token.")
    return {"token": token, "expires_at": body["expireTime"]}


__all__ = [
    "GeminiAPIError",
    "INPUT_SAMPLE_RATE",
    "OUTPUT_SAMPLE_RATE",
    "SEARCH_TOOL_NAME",
    "build_setup",
    "create_session_token",
    "live_enabled",
    "live_instructions",
    "live_model",
    "live_voice",
    "requests",
    "ws_url",
]
