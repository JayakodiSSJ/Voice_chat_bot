import json

import custom_agent_chat_service as svc
import openai_service


class FakeResponse:
    status_code = 200
    ok = True
    text = ""

    def __init__(self, events):
        self._lines = []
        for event in events:
            self._lines.append(f"data: {json.dumps(event)}".encode())
            self._lines.append(b"")

    def iter_lines(self, decode_unicode=True):
        return iter(self._lines)

    def close(self):
        pass


def test_stream_text_yields_deltas(monkeypatch):
    events = [
        {"type": "response.output_text.delta", "delta": "Hello "},
        {"type": "response.output_text.delta", "delta": "world."},
        {"type": "response.completed", "response": {"usage": {"input_tokens": 3, "output_tokens": 2}}},
    ]
    monkeypatch.setattr(openai_service._SESSION, "post", lambda *a, **k: FakeResponse(events))
    out = list(
        openai_service.openai_service.stream_text(
            api_key="k", model="m", instructions="i", input_messages=[], max_output_tokens=50
        )
    )
    assert "".join(out) == "Hello world."


def test_stream_text_raises_without_text(monkeypatch):
    events = [{"type": "response.completed", "response": {}}]
    monkeypatch.setattr(openai_service._SESSION, "post", lambda *a, **k: FakeResponse(events))
    try:
        list(openai_service.openai_service.stream_text(api_key="k", model="m", instructions="i", input_messages=[], max_output_tokens=50))
    except Exception:
        return
    raise AssertionError("expected an error")


def test_voice_prompt_is_language_aware():
    kwargs = dict(agent_name="Bot", question="q", history=[], context_blocks=["doc"], response_mode="voice")
    si = svc.custom_agent_chat_service.build_answer_request(language="si", **kwargs)["instructions"]
    en = svc.custom_agent_chat_service.build_answer_request(language="en", **kwargs)["instructions"]
    assert si != en and "Sinhala" in si and "English" in en


def test_http_sinhala_voice_is_used_and_falls_back_to_piper(monkeypatch):
    import io
    import wave

    import gemini_service
    import http_sinhala_tts_service as http_mod

    monkeypatch.setenv("SINHALA_TTS_ENGINE", "http")
    monkeypatch.setenv("SINHALA_TTS_URL", "http://tts.invalid/tts")
    assert gemini_service.sinhala_tts_engine() == "http"
    assert gemini_service.sinhala_tts_voice() is http_mod.http_sinhala_tts

    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000); w.writeframes(b"\x01\x00" * 100)
    good = buffer.getvalue()

    class Ok:
        content = good
        def raise_for_status(self): pass

    monkeypatch.setattr(http_mod.requests, "post", lambda *a, **k: Ok())
    assert http_mod.http_sinhala_tts.synthesize("ආයුබෝවන්") == good

    def boom(*a, **k):
        raise http_mod.requests.ConnectionError("down")

    monkeypatch.setattr(http_mod.requests, "post", boom)
    monkeypatch.setattr(http_mod.piper_sinhala_tts, "synthesize", lambda text: b"PIPER")
    assert http_mod.http_sinhala_tts.synthesize("ආයුබෝවන්") == b"PIPER"


class FakeGeminiResponse:
    def __init__(self, events, status=200, error=None):
        self.status_code = status
        self.ok = status < 400
        self._error = error
        self._lines = []
        for event in events:
            self._lines.append(b"data: " + json.dumps(event).encode())
            self._lines.append(b"")

    def json(self):
        return {"error": {"message": self._error}} if self._error else {}

    def iter_lines(self, decode_unicode=False):
        return iter(self._lines)

    def close(self):
        pass


def _chunk(text, thought=False, usage=None):
    part = {"text": text}
    if thought:
        part["thought"] = True
    event = {"candidates": [{"content": {"parts": [part]}}]}
    if usage:
        event["usageMetadata"] = usage
    return event


def test_gemini_stream_yields_text_skips_thoughts_and_sends_system_prompt(monkeypatch):
    import gemini_chat_service as g

    monkeypatch.setenv("GEMINI_API_KEY", "k")
    seen = {}

    def post(url, **kwargs):
        seen["url"], seen["body"] = url, kwargs["json"]
        return FakeGeminiResponse(
            [_chunk("hidden", thought=True), _chunk("ආයුබෝවන් "), _chunk("ඔබට.", usage={"promptTokenCount": 5, "candidatesTokenCount": 3, "totalTokenCount": 8})]
        )

    monkeypatch.setattr(g._SESSION, "post", post)
    out = "".join(
        g.stream_text(
            instructions="be brief",
            input_messages=[{"role": "assistant", "content": "skipped"}, {"role": "user", "content": "hi"}, {"role": "user", "content": "there"}],
            max_output_tokens=50,
        )
    )
    assert out == "ආයුබෝවන් ඔබට."
    assert seen["body"]["systemInstruction"]["parts"][0]["text"] == "be brief"
    assert [c["role"] for c in seen["body"]["contents"]] == ["user"]  # leading model turn dropped, user turns merged
    assert "streamGenerateContent" in seen["url"]


def test_gemini_retries_without_thinking_setting(monkeypatch):
    import gemini_chat_service as g

    monkeypatch.setenv("GEMINI_API_KEY", "k")
    calls = []

    def post(url, **kwargs):
        calls.append("thinkingConfig" in kwargs["json"]["generationConfig"])
        if len(calls) == 1:
            return FakeGeminiResponse([], status=400, error="Thinking level is not supported")
        return FakeGeminiResponse([_chunk("ok")])

    monkeypatch.setattr(g._SESSION, "post", post)
    assert "".join(g.stream_text(instructions="i", input_messages=[{"role": "user", "content": "q"}], max_output_tokens=10)) == "ok"
    assert calls == [True, False]


def test_voice_answer_falls_back_to_openai_when_gemini_fails_first(monkeypatch):
    import gemini_chat_service as g

    monkeypatch.setenv("VOICE_LLM_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    request = {"model": "m", "instructions": "i", "input_messages": [{"role": "user", "content": "q"}], "max_output_tokens": 10}

    def boom(**kwargs):
        raise RuntimeError("quota")
        yield  # pragma: no cover

    monkeypatch.setattr(g, "stream_text", boom)
    monkeypatch.setattr(openai_service.openai_service, "stream_text", lambda **kw: iter(["from ", "openai"]))
    out = "".join(svc.CustomAgentChatService._stream_gemini_then_openai("key", request))
    assert out == "from openai"
    assert g.voice_provider() == "gemini"
    monkeypatch.delenv("VOICE_LLM_PROVIDER")
    assert g.voice_provider() == "openai"
