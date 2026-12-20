from __future__ import annotations

import io
import os
import re
import threading
from pathlib import Path

from gemini_service import CUSTOM_VOCABULARY, _validate_wav_audio


DEFAULT_WHISPER_MODEL_PATH = "/app/models/whisper"
# Stock multilingual Whisper "base" used only to tell English from other speech. The Sinhala
# fine-tune labels accented or slightly noisy English as Sinhala (en=0.00-0.02 on real
# microphones) and then writes it out as Sinhala gibberish.
DEFAULT_WHISPER_LID_MODEL_PATH = "/app/models/whisper-lid"
# Stock English-only Whisper small. English speech uses it when installed: it is faster and more
# accurate on English than the Sinhala fine-tune, which is kept for Sinhala.
DEFAULT_WHISPER_EN_MODEL_PATH = "/app/models/whisper-en"
# The stock model scored English 0.57-0.98 and Sinhala at most 0.07 for "en", even with noise.
DEFAULT_ENGLISH_THRESHOLD = 0.3
DEFAULT_AUTO_LANGUAGES = ("si", "en")
# Auto mode: a clip with less speech than this keeps the previous turn's language. One word
# ("ok", "හරි", "thanks") is too little to tell Sinhala from English reliably.
DEFAULT_MIN_DETECT_SECONDS = 0.8
# Auto mode: an English score this close to the threshold is too unsure to switch language,
# so the previous turn's language is kept.
DEFAULT_ENGLISH_MARGIN = 0.1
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


def english_threshold() -> float:
    try:
        value = float(os.getenv("WHISPER_ENGLISH_THRESHOLD", str(DEFAULT_ENGLISH_THRESHOLD)))
    except ValueError:
        return DEFAULT_ENGLISH_THRESHOLD
    return value if 0.0 < value < 1.0 else DEFAULT_ENGLISH_THRESHOLD


def _float_setting(env_name: str, default: float, low: float, high: float) -> float:
    try:
        value = float(os.getenv(env_name, "").strip() or default)
    except ValueError:
        return default
    return value if low <= value <= high else default


def min_detect_seconds() -> float:
    """Speech shorter than this (WHISPER_MIN_DETECT_SECONDS) keeps the previous turn's language."""
    return _float_setting("WHISPER_MIN_DETECT_SECONDS", DEFAULT_MIN_DETECT_SECONDS, 0.0, 10.0)


def english_margin() -> float:
    """English scores within this distance of the threshold (WHISPER_ENGLISH_MARGIN) are "unsure"."""
    return _float_setting("WHISPER_ENGLISH_MARGIN", DEFAULT_ENGLISH_MARGIN, 0.0, 0.5)


def _vad_speech(audio):
    """Only the speech in the recording (Silero VAD), an empty array when there is none, or None
    when VAD is unavailable."""
    import numpy as np

    try:
        from faster_whisper.vad import VadOptions, collect_chunks, get_speech_timestamps

        chunks, _metadata = collect_chunks(audio, get_speech_timestamps(audio, VadOptions()))
        return np.concatenate(chunks) if chunks else audio[:0]
    except Exception:  # VAD is an improvement only.
        return None


def _speech_only(audio, vad_speech=None):
    """The audio with silence removed (Silero VAD), so detection hears speech, not room noise."""
    speech = _vad_speech(audio) if vad_speech is None else vad_speech
    if speech is None or not len(speech):
        return audio  # detect on the whole recording instead
    # Under half a second of speech is too little to detect a language from.
    return speech if len(speech) >= WHISPER_SAMPLE_RATE // 2 else audio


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

    _NOT_LOADED = object()

    def __init__(self) -> None:
        self._model = None
        self._detector = self._NOT_LOADED
        self._english = self._NOT_LOADED
        self._lock = threading.Lock()

    @staticmethod
    def model_path() -> Path:
        return Path(
            os.getenv("WHISPER_MODEL_PATH", DEFAULT_WHISPER_MODEL_PATH).strip()
            or DEFAULT_WHISPER_MODEL_PATH
        )

    def is_installed(self) -> bool:
        return (self.model_path() / "model.bin").is_file()

    @staticmethod
    def english_model_path() -> Path:
        return Path(
            os.getenv("WHISPER_EN_MODEL_PATH", DEFAULT_WHISPER_EN_MODEL_PATH).strip()
            or DEFAULT_WHISPER_EN_MODEL_PATH
        )

    def _load_english(self):
        """The dedicated English model, or None (then the main model transcribes English too)."""
        if self._english is self._NOT_LOADED:
            self._english = None
            if (self.english_model_path() / "model.bin").is_file():
                self._english = self._create_model(str(self.english_model_path()), "English speech recognition")
        return self._english

    @staticmethod
    def detector_path() -> Path:
        return Path(
            os.getenv("WHISPER_LID_MODEL_PATH", DEFAULT_WHISPER_LID_MODEL_PATH).strip()
            or DEFAULT_WHISPER_LID_MODEL_PATH
        )

    def _load_detector(self):
        """The language-detection model, or None when it is not installed (then the main model detects)."""
        if self._detector is self._NOT_LOADED:
            self._detector = None
            if (self.detector_path() / "model.bin").is_file():
                self._detector = self._create_model(str(self.detector_path()), "language detection")
            else:
                print(
                    f"WARN Whisper language-detection model not found at {self.detector_path()}; "
                    "Auto mode uses the speech model, which often mistakes English for Sinhala.",
                    flush=True,
                )
        return self._detector

    @staticmethod
    def _create_model(model_path: str, purpose: str):
        from faster_whisper import WhisperModel

        if whisper_device() == "cuda":
            try:
                # Sinhala needs many decoder steps; on the GPU a phrase takes well under
                # a second instead of 7-26 s on a (battery-throttled) laptop CPU.
                model = WhisperModel(
                    model_path,
                    device="cuda",
                    compute_type=os.getenv("WHISPER_GPU_COMPUTE_TYPE", "").strip() or "float16",
                )
                print(f"INFO Whisper {purpose} running on the GPU (CUDA).", flush=True)
                return model
            except Exception as exc:  # Missing CUDA libraries or no usable GPU.
                print(f"WARN Whisper GPU unavailable ({type(exc).__name__}: {exc}); using CPU.", flush=True)
        model = WhisperModel(
            model_path,
            device="cpu",
            compute_type=os.getenv("WHISPER_COMPUTE_TYPE", "").strip() or "int8",
            cpu_threads=_positive_int("WHISPER_CPU_THREADS", 8),
        )
        print(f"INFO Whisper {purpose} running on the CPU.", flush=True)
        return model

    def _load_model(self):
        if self._model is None:
            if not self.is_installed():
                raise RuntimeError("The local Whisper speech recognition model is not installed.")
            # faster-whisper is imported lazily so the rest of the backend does not require it.
            self._model = self._create_model(str(self.model_path()), "speech recognition")
        return self._model

    def warm_up(self) -> None:
        """Load the model and run one tiny decode so the first real request is not slow
        (loading plus GPU initialisation took ~16 s on first use in each worker)."""
        import numpy as np

        # Silence makes the Sinhala model hallucinate; with faster-whisper's default temperature
        # fallback ladder the warm-up decode never finished (thousands of CPU-seconds per worker)
        # while holding the lock, so every /voice/stt request hit gunicorn's timeout. A few greedy
        # tokens are enough to initialise the decoder.
        bounded = dict(
            beam_size=1, vad_filter=False, condition_on_previous_text=False,
            temperature=0.0, without_timestamps=True, max_new_tokens=8,
        )
        with self._lock:
            model = self._load_model()
            segments, _info = model.transcribe(
                np.zeros(WHISPER_SAMPLE_RATE, dtype=np.float32), language="si", **bounded
            )
            list(segments)
            english = self._load_english()
            if english is not None:
                list(english.transcribe(
                    np.zeros(WHISPER_SAMPLE_RATE, dtype=np.float32), language="en", **bounded
                )[0])
            detector = self._load_detector()
            if detector is not None:
                detector.detect_language(audio=np.zeros(WHISPER_SAMPLE_RATE, dtype=np.float32))

    def transcribe(self, audio_bytes: bytes, language_code: str | None = None) -> str:
        return self.transcribe_detailed(audio_bytes, language_code=language_code)["text"]

    def transcribe_detailed(
        self,
        audio_bytes: bytes,
        language_code: str | None = None,
        fallback_language: str | None = None,
    ) -> dict:
        """Transcribe and report which language was used.

        Returns {"text", "language" (Whisper code such as "si"), "english_probability" (None when
        not measured), "language_source": "chosen" | "detected" | "previous"}.
        ``language_code`` None means Auto. ``fallback_language`` is the previous turn's language;
        Auto keeps it for clips too short or too unclear to judge, so a one-word "ok" or "හරි"
        does not flip the conversation into the other language.
        """
        if not audio_bytes:
            raise ValueError("The audio recording is empty.")
        _validate_wav_audio(audio_bytes, "audio/wav")
        # Route language codes look like "si-LK"; Whisper expects "si".
        language = language_code.split("-")[0].lower() if language_code else None
        fallback = fallback_language.split("-")[0].lower() if fallback_language else None
        if fallback not in auto_languages():
            fallback = None
        english_probability = None
        source = "chosen"

        with self._lock:
            model = self._load_model()
            audio = self._decode_audio(audio_bytes)
            if language is None:
                language, english_probability, source = self._detect_language_details(
                    model, audio, self._load_detector(), fallback=fallback
                )
            else:
                print(f"INFO Whisper language chosen on the voice screen: {language}", flush=True)
            if language == "en":
                english_model = self._load_english()
                if english_model is not None:
                    model = english_model
            segments, _info = model.transcribe(
                audio,
                language=language,
                # Sinhala keeps a wide beam (accuracy); English is clear enough for a single greedy pass,
                # which is several times faster.
                beam_size=_positive_int("WHISPER_BEAM_SIZE_EN", 1) if language == "en" else _positive_int("WHISPER_BEAM_SIZE", 5),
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
        return {
            "text": "" if dropped else transcript,
            "language": language,
            "english_probability": english_probability,
            "language_source": source,
        }

    @staticmethod
    def _decode_audio(audio_bytes: bytes):
        from faster_whisper import decode_audio

        return decode_audio(io.BytesIO(audio_bytes), sampling_rate=WHISPER_SAMPLE_RATE)

    @staticmethod
    def _detect_allowed_language(model, audio, detector=None) -> str:
        """Pick the most likely language among auto_languages() only."""
        return WhisperSTT._detect_language_details(model, audio, detector)[0]

    @staticmethod
    def _detect_language_details(model, audio, detector=None, fallback=None) -> tuple[str, float | None, str]:
        """Pick the most likely language among auto_languages(): (language, English score, source).

        The stock detector decides "English or not"; the speech model picks among the rest,
        because the stock model often hears noisy Sinhala as Hindi or Urdu. With a ``fallback``
        (the previous turn's language), very short or borderline clips keep that language.
        """
        allowed = auto_languages()
        if len(allowed) == 1:
            return allowed[0], None, "detected"
        vad_speech = _vad_speech(audio)
        speech = _speech_only(audio, vad_speech)
        speech_seconds = (len(vad_speech) if vad_speech is not None else len(audio)) / WHISPER_SAMPLE_RATE
        if fallback and speech_seconds < min_detect_seconds():
            print(
                f"INFO Whisper auto language: only {speech_seconds:.1f}s of speech -> keeping {fallback}",
                flush=True,
            )
            return fallback, None, "previous"
        english = None
        if detector is not None and "en" in allowed:
            english = float(dict(detector.detect_language(audio=speech)[2]).get("en", 0.0))
            threshold = english_threshold()
            if fallback and abs(english - threshold) < english_margin():
                print(
                    f"INFO Whisper English check: en={english:.3f} is too close to {threshold:.2f}"
                    f" -> keeping {fallback}",
                    flush=True,
                )
                return fallback, english, "previous"
            is_english = english >= threshold
            print(
                f"INFO Whisper English check: en={english:.3f} (threshold {threshold:.2f})"
                f" -> {'en' if is_english else 'not English'}",
                flush=True,
            )
            if is_english:
                return "en", english, "detected"
            allowed = tuple(code for code in allowed if code != "en")
            if len(allowed) == 1:
                return allowed[0], english, "detected"
        _language, _probability, all_probabilities = model.detect_language(audio=speech)
        scores = dict(all_probabilities)
        chosen = max(allowed, key=lambda code: scores.get(code, 0.0))
        summary = " ".join(f"{code}={scores.get(code, 0.0):.3f}" for code in allowed)
        print(f"INFO Whisper auto language: {summary} -> {chosen}", flush=True)
        return chosen, english, "detected"


whisper_stt = WhisperSTT()
