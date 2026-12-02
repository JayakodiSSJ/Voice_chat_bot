from __future__ import annotations

import io
import os
import re
import threading
from pathlib import Path

from gemini_service import CUSTOM_VOCABULARY, _validate_wav_audio


DEFAULT_WHISPER_MODEL_PATH = "/app/models/whisper"
DEFAULT_AUTO_LANGUAGES = ("si", "en")
WHISPER_SAMPLE_RATE = 16000


def auto_languages() -> tuple[str, ...]:
    """Languages "Auto" may pick (WHISPER_AUTO_LANGUAGES, default "si,en").

    Unrestricted detection guessed Hindi, Urdu, Portuguese or Georgian for Sinhala
    speech, and the agent then replied in that language.
    """
    configured = os.getenv("WHISPER_AUTO_LANGUAGES", "")
    codes = tuple(code.strip().lower() for code in configured.split(",") if code.strip())
    return codes or DEFAULT_AUTO_LANGUAGES


def stt_provider() -> str:
    """Return the configured speech-to-text provider: local "whisper" (default) or "gemini"."""
    provider = os.getenv("STT_PROVIDER", "").strip().lower()
    return provider if provider in {"whisper", "gemini"} else "whisper"


# A word or phrase of up to four words, repeated three or more times in a row.
_REPEATED_PHRASE = re.compile(r"(?<!\S)(\S+(?:\s+\S+){0,3}?)(?:\s+\1){2,}(?!\S)")
# One to six non-digit characters repeated four or more times inside a word ("යින්ද්ද්ද්ද්ද්").
# Digits are excluded so phone numbers such as 0112222222 stay intact.
_REPEATED_CHARACTERS = re.compile(r"((?:(?!\d)\S){1,6}?)\1{3,}")


def collapse_repeated_phrases(text: str) -> str:
    """Remove decoder loops ("හිමින් හිමින් හිමින් …") while keeping one copy.

    Two repeats are left alone because reduplication is normal Sinhala ("හෙමින් හෙමින්").
    A trailing replacement character from a cut-off multi-byte letter is dropped.
    """
    text = _REPEATED_CHARACTERS.sub(r"\1", text.replace("�", "")).strip()
    previous = None
    while previous != text:
        previous, text = text, _REPEATED_PHRASE.sub(r"\1", text)
    return re.sub(r"\s+", " ", text).strip()


# Normal speech is ~2-3 words per second; more than this in a transcript means invented text.
MAX_WORDS_PER_SECOND = 5


def _hotwords_enabled() -> bool:
    return os.getenv("WHISPER_HOTWORDS", "").strip().lower() in {"1", "true", "yes"}


def _loudness(audio) -> str:
    """Recording level for the log, e.g. "level -28 dBFS, peak -6 dBFS" (0 dBFS = full scale)."""
    import numpy as np

    if not len(audio):
        return "empty"
    rms = float(np.sqrt(np.mean(np.square(audio))))
    peak = float(np.max(np.abs(audio)))
    to_db = lambda value: 20 * np.log10(max(value, 1e-9))  # noqa: E731
    return f"level {to_db(rms):.0f} dBFS, peak {to_db(peak):.0f} dBFS"


def _positive_int(env_name: str, default: int) -> int:
    try:
        value = int(os.getenv(env_name, str(default)))
    except ValueError:
        return default
    return value if value > 0 else default


def whisper_device() -> str:
    """"cuda" or "cpu". WHISPER_DEVICE=auto (default) uses the GPU when one is visible."""
    configured = os.getenv("WHISPER_DEVICE", "").strip().lower() or "auto"
    if configured in {"cpu", "cuda"}:
        return configured
    try:
        import ctranslate2

        return "cuda" if ctranslate2.get_cuda_device_count() > 0 else "cpu"
    except Exception:  # ctranslate2 missing or built without CUDA.
        return "cpu"


class WhisperSTT:
    """Local faster-whisper transcription; the model is loaded once per process."""

    def __init__(self) -> None:
        self._model = None
        self._lock = threading.Lock()

    @staticmethod
    def model_path() -> Path:
        return Path(
            os.getenv("WHISPER_MODEL_PATH", DEFAULT_WHISPER_MODEL_PATH).strip()
            or DEFAULT_WHISPER_MODEL_PATH
        )

    def is_installed(self) -> bool:
        return (self.model_path() / "model.bin").is_file()

    def _load_model(self):
        if self._model is None:
            if not self.is_installed():
                raise RuntimeError("The local Whisper speech recognition model is not installed.")
            # Imported lazily so the rest of the backend does not require faster-whisper.
            from faster_whisper import WhisperModel

            model_path = str(self.model_path())
            if whisper_device() == "cuda":
                try:
                    # Sinhala needs many decoder steps; on the GPU a phrase takes well under
                    # a second instead of 7-26 s on a (battery-throttled) laptop CPU.
                    self._model = WhisperModel(
                        model_path,
                        device="cuda",
                        compute_type=os.getenv("WHISPER_GPU_COMPUTE_TYPE", "").strip() or "float16",
                    )
                    print("INFO Whisper running on the GPU (CUDA).", flush=True)
                    return self._model
                except Exception as exc:  # Missing CUDA libraries or no usable GPU.
                    print(f"WARN Whisper GPU unavailable ({type(exc).__name__}: {exc}); using CPU.", flush=True)
            self._model = WhisperModel(
                model_path,
                device="cpu",
                compute_type=os.getenv("WHISPER_COMPUTE_TYPE", "").strip() or "int8",
                cpu_threads=_positive_int("WHISPER_CPU_THREADS", 8),
            )
            print("INFO Whisper running on the CPU.", flush=True)
        return self._model

    def warm_up(self) -> None:
        """Load the model and run one tiny decode so the first real request is not slow
        (loading plus GPU initialisation took ~16 s on first use in each worker)."""
        import numpy as np

        with self._lock:
            model = self._load_model()
            segments, _info = model.transcribe(
                np.zeros(WHISPER_SAMPLE_RATE, dtype=np.float32), language="si", beam_size=1,
                vad_filter=False, condition_on_previous_text=False,
            )
            list(segments)

    def transcribe(self, audio_bytes: bytes, language_code: str | None = None) -> str:
        if not audio_bytes:
            raise ValueError("The audio recording is empty.")
        _validate_wav_audio(audio_bytes, "audio/wav")
        # Route language codes look like "si-LK"; Whisper expects "si".
        language = language_code.split("-")[0].lower() if language_code else None

        with self._lock:
            model = self._load_model()
            audio = self._decode_audio(audio_bytes)
            if language is None:
                language = self._detect_allowed_language(model, audio)
            else:
                print(f"INFO Whisper language chosen on the voice screen: {language}", flush=True)
            segments, _info = model.transcribe(
                audio,
                language=language,
                beam_size=_positive_int("WHISPER_BEAM_SIZE", 5),
                # Off by default: on unclear audio the Sinhala-tuned model filled transcripts with
                # the hint words ("Mbps 4G 5G 5G"). WHISPER_HOTWORDS=true re-enables them (English only).
                hotwords=" ".join(CUSTOM_VOCABULARY) if language == "en" and _hotwords_enabled() else None,
                condition_on_previous_text=False,
                # A single greedy pass with repeat blocking avoids long hallucination loops
                # (temperature fallback took ~50 s on unclear audio during testing).
                temperature=0.0,
                # Sinhala letters span several byte tokens, so blocking repeated 3-grams forced
                # wrong characters (e.g. "ප්වේකේ්‌ජ" for "පැකේජ"); only English gets the block.
                no_repeat_ngram_size=3 if language == "en" else 0,
                # Loops usually start in trailing silence; Silero VAD trims it first.
                vad_filter=True,
            )
            # Segments are generated lazily, so consume them while holding the lock.
            texts = [segment.text.strip() for segment in segments]
        transcript = collapse_repeated_phrases(" ".join(text for text in texts if text))
        duration = len(audio) / WHISPER_SAMPLE_RATE
        word_count = len(transcript.split())
        dropped = word_count > max(MAX_WORDS_PER_SECOND * duration, 8)
        print(
            f"INFO Whisper heard {duration:.1f}s, {_loudness(audio)}, language={language}, "
            f"{word_count} words{' (dropped as made up)' if dropped else ''}: {transcript[:160]!r}",
            flush=True,
        )
        # Far more words than the recording could hold ("4G 5G 4G 3G 4K ... 116 136") is invented.
        return "" if dropped else transcript

    @staticmethod
    def _decode_audio(audio_bytes: bytes):
        from faster_whisper import decode_audio

        return decode_audio(io.BytesIO(audio_bytes), sampling_rate=WHISPER_SAMPLE_RATE)

    @staticmethod
    def _detect_allowed_language(model, audio) -> str:
        """Pick the most likely language among auto_languages() only."""
        allowed = auto_languages()
        if len(allowed) == 1:
            return allowed[0]
        _language, _probability, all_probabilities = model.detect_language(audio=audio)
        scores = dict(all_probabilities)
        chosen = max(allowed, key=lambda code: scores.get(code, 0.0))
        summary = " ".join(f"{code}={scores.get(code, 0.0):.3f}" for code in allowed)
        print(f"INFO Whisper auto language: {summary} -> {chosen}", flush=True)
        return chosen


whisper_stt = WhisperSTT()
