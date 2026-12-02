"""Load the speech models when a worker starts instead of on the first voice request.

Each gunicorn worker loads its own copies. Without this, the first recording in every
worker waited ~16 s for Whisper (plus ~2 s per Piper voice) and looked like no response.
VOICE_PRELOAD=false turns it off.
"""
from __future__ import annotations

import os
import threading
import time


def _warm_up() -> None:
    from piper_tts_service import piper_english_tts, piper_sinhala_tts
    from whisper_stt_service import stt_provider, whisper_stt

    started = time.time()
    steps = []
    if stt_provider() == "whisper" and whisper_stt.is_installed():
        steps.append(("Whisper", whisper_stt.warm_up))
    for name, voice, text in (
        ("Piper Sinhala", piper_sinhala_tts, "ආයුබෝවන්"),
        ("Piper English", piper_english_tts, "Hello"),
    ):
        if voice.is_installed():
            steps.append((name, lambda voice=voice, text=text: voice.synthesize(text)))
    for name, step in steps:
        try:
            step()
        except Exception as exc:  # Warm-up must never break the app; the first request retries.
            print(f"WARN Voice warm-up of {name} failed: {type(exc).__name__}: {exc}", flush=True)
    print(f"INFO Voice models warmed up in {time.time() - started:.1f}s (pid {os.getpid()}).", flush=True)


def start_voice_warmup() -> threading.Thread | None:
    if os.getenv("VOICE_PRELOAD", "true").strip().lower() in {"0", "false", "no"}:
        return None
    thread = threading.Thread(target=_warm_up, name="voice-warmup", daemon=True)
    thread.start()
    return thread
