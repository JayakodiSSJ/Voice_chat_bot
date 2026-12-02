from __future__ import annotations

import os
from xml.sax.saxutils import escape

import requests

DEFAULT_SINHALA_VOICE = "si-LK-SameeraNeural"  # male Sinhala neural voice
OUTPUT_FORMAT = "riff-24khz-16bit-mono-pcm"  # plain WAV the browser can play directly


class AzureSpeechTTS:
    """Male Sinhala speech from Azure AI Speech (REST, no SDK needed).

    Needs AZURE_SPEECH_KEY and AZURE_SPEECH_REGION (e.g. "southeastasia").
    AZURE_SPEECH_SINHALA_VOICE overrides the voice; default is si-LK-SameeraNeural (male).
    """

    @staticmethod
    def _key() -> str:
        return os.getenv("AZURE_SPEECH_KEY", "").strip()

    @staticmethod
    def _region() -> str:
        return os.getenv("AZURE_SPEECH_REGION", "").strip()

    def is_configured(self) -> bool:
        return bool(self._key() and self._region())

    def voice_name(self) -> str:
        return os.getenv("AZURE_SPEECH_SINHALA_VOICE", "").strip() or DEFAULT_SINHALA_VOICE

    def synthesize(self, text: str) -> bytes:
        if not text.strip():
            raise ValueError("Text is required.")
        if not self.is_configured():
            raise RuntimeError("Azure Speech is not configured.")
        ssml = (
            "<speak version='1.0' xml:lang='si-LK'>"
            f"<voice xml:lang='si-LK' name='{self.voice_name()}'>{escape(text)}</voice>"
            "</speak>"
        )
        try:
            response = requests.post(
                f"https://{self._region()}.tts.speech.microsoft.com/cognitiveservices/v1",
                headers={
                    "Ocp-Apim-Subscription-Key": self._key(),
                    "Content-Type": "application/ssml+xml",
                    "X-Microsoft-OutputFormat": OUTPUT_FORMAT,
                    "User-Agent": "voice-chat-bot",
                },
                data=ssml.encode("utf-8"),
                timeout=int(os.getenv("AZURE_SPEECH_TIMEOUT_SECONDS", "30") or 30),
            )
        except requests.RequestException as exc:
            raise RuntimeError(f"Azure Speech request failed: {type(exc).__name__}") from exc
        if not response.ok:
            raise RuntimeError(f"Azure Speech returned status {response.status_code}.")
        audio = response.content
        if len(audio) <= 44 or audio[:4] != b"RIFF" or audio[8:12] != b"WAVE":
            raise RuntimeError("Azure Speech returned invalid WAV audio.")
        return audio


azure_speech_tts = AzureSpeechTTS()
