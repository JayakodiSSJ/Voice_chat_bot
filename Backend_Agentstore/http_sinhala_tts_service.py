from __future__ import annotations

import io
import os
import wave

import requests

from piper_tts_service import piper_sinhala_tts


class HttpSinhalaTTS:
    """Male Sinhala speech from a separate local server (POST {"text": ...} -> WAV).

    This is the same natural male VITS voice (Dialog SinhalaVITS-TTS-M2, "Roshan") that the
    mental-health bot uses. SINHALA_TTS_URL points at it, e.g. http://host.docker.internal:5005/tts
    when the backend runs in Docker and the server runs on the Windows host. If the server does
    not answer, the local male Piper voice speaks instead so the reply is never silent.
    """

    @staticmethod
    def url() -> str:
        return os.getenv("SINHALA_TTS_URL", "").strip()

    def is_configured(self) -> bool:
        return bool(self.url())

    @staticmethod
    def _timeout() -> float:
        try:
            return float(os.getenv("SINHALA_TTS_TIMEOUT", "20") or 20)
        except ValueError:
            return 20.0

    def synthesize(self, text: str) -> bytes:
        if not text.strip():
            raise ValueError("Text is required.")
        try:
            response = requests.post(self.url(), json={"text": text.strip()}, timeout=self._timeout())
            response.raise_for_status()
            audio = response.content
            with wave.open(io.BytesIO(audio), "rb") as wav_file:
                if wav_file.getnframes() <= 0:
                    raise RuntimeError("empty audio")
            return audio
        except (requests.RequestException, wave.Error, RuntimeError, EOFError) as exc:
            print(f"WARN Sinhala TTS server failed ({type(exc).__name__}); using local Piper.", flush=True)
            return piper_sinhala_tts.synthesize(text)

    def warm_up(self) -> None:
        self.synthesize("ආයුබෝවන්.")


http_sinhala_tts = HttpSinhalaTTS()
