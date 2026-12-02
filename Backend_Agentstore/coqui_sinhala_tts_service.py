from __future__ import annotations

import io
import os
import re
import threading
import wave
from pathlib import Path


DEFAULT_MODEL_DIR = "/app/models/sinhala-coqui"
DEFAULT_SPEAKER = "mettananda"  # male voice in deathlegionteam/sinhala-tts-vits
MODEL_FILES = ("config.json", "speakers.json", "sinhala_tts_vits_model.safetensors")
OUTPUT_SAMPLE_RATE = 16000


# The Coqui model's vocabulary has no digits, so numbers are spelled out in Sinhala first
# (Piper did this through espeak). Final forms end a number; attributive forms join a
# following unit, e.g. 2500 -> දෙදහස් පන්සියය.
_ONES = ("බිංදුව", "එක", "දෙක", "තුන", "හතර", "පහ", "හය", "හත", "අට", "නවය")
_ONES_ATTR = ("", "එක්", "දෙ", "තුන්", "හාර", "පන්", "හය", "හත්", "අට", "නව")
_TEENS = ("දහය", "එකොළහ", "දොළහ", "දහතුන", "දාහතර", "පහළොව", "දහසය", "දාහත", "දහඅට", "දහනවය")
_TEENS_ATTR = ("දස", "එකොළොස්", "දොළොස්", "දහතුන්", "දාහතර", "පහළොස්", "දහසය", "දාහත්", "දහඅට", "දහනව")
_TENS = ("", "", "විස්ස", "තිහ", "හතළිහ", "පනහ", "හැට", "හැත්තෑව", "අසූව", "අනූව")
_TENS_ATTR = ("", "", "විසි", "තිස්", "හතළිස්", "පනස්", "හැට", "හැත්තෑ", "අසූ", "අනූ")
# Larger units: (value, final form, form when more of the number follows).
_LARGE_UNITS = ((10_000_000, "කෝටිය", "කෝටි"), (100_000, "ලක්ෂය", "ලක්ෂ"), (1000, "දහස", "දහස්"))
_MAX_SPOKEN_NUMBER = 999_999_999


def _below_hundred(number: int, attributive: bool) -> str:
    if number < 10:
        return _ONES_ATTR[number] if attributive else _ONES[number]
    if number < 20:
        return (_TEENS_ATTR if attributive else _TEENS)[number - 10]
    tens, ones = divmod(number, 10)
    if ones == 0:
        return (_TENS_ATTR if attributive else _TENS)[tens]
    return f"{_TENS_ATTR[tens]}{_ONES_ATTR[ones] if attributive else ' ' + _ONES[ones]}"


def _below_thousand(number: int, attributive: bool = False) -> str:
    hundreds, rest = divmod(number, 100)
    if not hundreds:
        return _below_hundred(rest, attributive)
    prefix = "එක" if hundreds == 1 else _ONES_ATTR[hundreds]
    if rest == 0:
        return f"{prefix}සිය" if attributive else ("සියය" if hundreds == 1 else f"{prefix}සියය")
    return f"{prefix}සිය {_below_hundred(rest, attributive)}"


def sinhala_number_words(number: int) -> str:
    """Spell out 0..999,999,999 in Sinhala words."""
    if number == 0:
        return _ONES[0]
    parts = []
    for value, final_form, joining_form in _LARGE_UNITS:
        count, number = divmod(number, value)
        if count:
            parts.append(_below_thousand(count, attributive=True) + (joining_form if number else final_form))
    if number:
        parts.append(_below_thousand(number))
    return " ".join(parts)


def _spell_digits(digits: str) -> str:
    return " ".join(_ONES[int(digit)] for digit in digits)


def _spell_number(match: re.Match[str]) -> str:
    integer, fraction = match.group("int").replace(",", ""), match.group("frac")
    if (len(integer) > 1 and integer.startswith("0")) or int(integer) > _MAX_SPOKEN_NUMBER:
        words = _spell_digits(integer)  # phone numbers, account numbers, codes
    else:
        words = sinhala_number_words(int(integer))
    if fraction:
        words += " දශම " + _spell_digits(fraction)
    if match.group("pct"):
        words = "සියයට " + words
    return words


_NUMBER_PATTERN = re.compile(
    r"(?P<int>\d{1,3}(?:,\d{3})+|\d+)(?:\.(?P<frac>\d+))?(?P<pct>\s*%)?"
)


def spell_out_numbers(text: str) -> str:
    """Replace digits with Sinhala words, e.g. "රුපියල් 2,500" -> "රුපියල් දෙදහස් පන්සියය"."""
    return _NUMBER_PATTERN.sub(_spell_number, text)


def _sinhala_cleaners(text: str) -> str:
    """Text cleaner named in the model's config.json; Coqui itself does not ship one."""
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", text)
    return re.sub(r"\s+", " ", text).strip()


def _register_sinhala_cleaners() -> None:
    import TTS.tts.utils.text.cleaners as cleaners

    if not hasattr(cleaners, "sinhala_cleaners"):
        cleaners.sinhala_cleaners = _sinhala_cleaners


class CoquiSinhalaTTS:
    """Optional male Sinhala voice (Coqui VITS). Torch and Coqui load lazily on first use,
    so deployments that keep SINHALA_TTS_ENGINE=piper never import them."""

    def __init__(self) -> None:
        self._model = None
        self._config = None
        self._lock = threading.Lock()

    def model_dir(self) -> Path:
        configured = os.getenv("COQUI_SINHALA_MODEL_DIR", "").strip()
        return Path(configured or DEFAULT_MODEL_DIR)

    def speaker(self) -> str:
        return os.getenv("COQUI_SINHALA_SPEAKER", "").strip() or DEFAULT_SPEAKER

    def is_installed(self) -> bool:
        model_dir = self.model_dir()
        return all((model_dir / name).is_file() for name in MODEL_FILES)

    def _load_model(self):
        if self._model is not None:
            return self._model
        if not self.is_installed():
            raise RuntimeError("The local Coqui Sinhala voice model is not installed.")

        from safetensors.torch import load_file
        from TTS.tts.configs.vits_config import VitsConfig
        from TTS.tts.models.vits import Vits
        from TTS.tts.utils.speakers import SpeakerManager
        from TTS.utils.audio import AudioProcessor

        try:
            from TTS.tts.utils.text import TTSTokenizer
        except ImportError:
            from TTS.tts.utils.text.tokenizer import TTSTokenizer

        _register_sinhala_cleaners()
        model_dir = self.model_dir()
        config = VitsConfig()
        config.load_json(str(model_dir / "config.json"))
        audio_processor = AudioProcessor.init_from_config(config)
        tokenizer, new_config = TTSTokenizer.init_from_config(config)
        speaker_manager = SpeakerManager()
        speaker_manager.load_ids_from_file(str(model_dir / "speakers.json"))

        model = Vits(new_config, audio_processor, tokenizer, speaker_manager)
        model.load_state_dict(
            load_file(str(model_dir / "sinhala_tts_vits_model.safetensors")), strict=False
        )
        model.eval()
        self._model, self._config = model, new_config
        return model

    def synthesize(self, text: str) -> bytes:
        if not text.strip():
            raise ValueError("Text is required.")
        text = spell_out_numbers(text)

        import numpy as np

        with self._lock:
            model = self._load_model()
            # Coqui 0.27 takes "speaker"; an unknown keyword such as speaker_id is silently ignored.
            outputs = model.synthesize(text, config=self._config, speaker=self.speaker())

        samples = np.asarray(outputs["wav"], dtype=np.float32).reshape(-1)
        if samples.size == 0:
            raise RuntimeError("Coqui did not generate any Sinhala speech audio.")
        pcm = (np.clip(samples, -1.0, 1.0) * 32767).astype("<i2").tobytes()

        wav_buffer = io.BytesIO()
        with wave.open(wav_buffer, "wb") as wav_file:
            wav_file.setnchannels(1)
            wav_file.setsampwidth(2)
            wav_file.setframerate(OUTPUT_SAMPLE_RATE)
            wav_file.writeframes(pcm)
        return wav_buffer.getvalue()


coqui_sinhala_tts = CoquiSinhalaTTS()
