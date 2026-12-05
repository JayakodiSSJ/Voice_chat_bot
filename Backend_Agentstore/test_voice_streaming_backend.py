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
