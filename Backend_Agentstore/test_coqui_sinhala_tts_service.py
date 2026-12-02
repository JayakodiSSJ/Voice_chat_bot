import io
import os
import tempfile
import unittest
import wave
from unittest.mock import patch

import numpy as np

import gemini_service
from coqui_sinhala_tts_service import (
    MODEL_FILES,
    CoquiSinhalaTTS,
    sinhala_number_words,
    spell_out_numbers,
)


class FakeModel:
    def __init__(self):
        self.calls = []

    def synthesize(self, text, config=None, *, speaker=None, **kwargs):
        self.calls.append((text, speaker))
        return {"wav": np.array([0.0, 0.5, -0.5, 2.0], dtype=np.float32)}


class CoquiSinhalaTTSTests(unittest.TestCase):
    def test_synthesis_returns_16khz_mono_wav_and_uses_configured_speaker(self):
        service = CoquiSinhalaTTS()
        model = FakeModel()
        service._model, service._config = model, object()

        with patch.dict(os.environ, {"COQUI_SINHALA_SPEAKER": "mettananda"}):
            audio = service.synthesize("ආයුබෝවන්")

        self.assertEqual(model.calls, [("ආයුබෝවන්", "mettananda")])
        with wave.open(io.BytesIO(audio), "rb") as wav:
            self.assertEqual(wav.getframerate(), 16000)
            self.assertEqual(wav.getnchannels(), 1)
            self.assertEqual(wav.getnframes(), 4)

    def test_empty_text_is_rejected(self):
        with self.assertRaises(ValueError):
            CoquiSinhalaTTS().synthesize("   ")

    def test_missing_model_files_are_reported_not_installed(self):
        with tempfile.TemporaryDirectory() as model_dir, patch.dict(
            os.environ, {"COQUI_SINHALA_MODEL_DIR": model_dir}
        ):
            service = CoquiSinhalaTTS()
            self.assertFalse(service.is_installed())
            with self.assertRaises(RuntimeError):
                service.synthesize("ආයුබෝවන්")
            for name in MODEL_FILES:
                open(os.path.join(model_dir, name), "wb").close()
            self.assertTrue(service.is_installed())


class SinhalaNumberSpellingTests(unittest.TestCase):
    def test_numbers_are_spelled_in_sinhala(self):
        cases = {
            0: "බිංදුව",
            15: "පහළොව",
            21: "විසි එක",
            100: "සියය",
            150: "එකසිය පනහ",
            1000: "එක්දහස",
            2500: "දෙදහස් පන්සියය",
            25000: "විසිපන්දහස",
            150000: "එක්ලක්ෂ පනස්දහස",
            10000000: "එක්කෝටිය",
        }
        for number, words in cases.items():
            with self.subTest(number=number):
                self.assertEqual(sinhala_number_words(number), words)

    def test_text_numbers_decimals_percentages_and_codes(self):
        self.assertEqual(spell_out_numbers("රුපියල් 2,500 කි"), "රුපියල් දෙදහස් පන්සියය කි")
        self.assertEqual(spell_out_numbers("4.5%"), "සියයට හතර දශම පහ")
        self.assertEqual(spell_out_numbers("011"), "බිංදුව එක එක")
        self.assertNotRegex(spell_out_numbers("1234567890123"), r"\d")

    def test_synthesis_receives_spelled_out_numbers(self):
        service = CoquiSinhalaTTS()
        model = FakeModel()
        service._model, service._config = model, object()

        service.synthesize("රුපියල් 2500")

        self.assertEqual(model.calls[0][0], "රුපියල් දෙදහස් පන්සියය")


class SinhalaVoiceSelectionTests(unittest.TestCase):
    def test_default_without_azure_is_local_male_piper(self):
        with patch.dict(os.environ, {"SINHALA_TTS_ENGINE": ""}, clear=True), patch.object(
            gemini_service.coqui_sinhala_tts, "is_installed", return_value=True
        ):
            self.assertIs(gemini_service.sinhala_tts_voice(), gemini_service.piper_sinhala_tts)

    def test_gemini_can_be_selected(self):
        with patch.dict(os.environ, {"SINHALA_TTS_ENGINE": "gemini"}):
            self.assertIsNone(gemini_service.sinhala_tts_voice())

    def test_coqui_is_used_when_selected_and_installed(self):
        with patch.dict(os.environ, {"SINHALA_TTS_ENGINE": "coqui"}), patch.object(
            gemini_service.coqui_sinhala_tts, "is_installed", return_value=True
        ):
            self.assertIs(gemini_service.sinhala_tts_voice(), gemini_service.coqui_sinhala_tts)

    def test_falls_back_to_male_piper_when_coqui_is_not_installed(self):
        with patch.dict(os.environ, {"SINHALA_TTS_ENGINE": "coqui"}), patch.object(
            gemini_service.coqui_sinhala_tts, "is_installed", return_value=False
        ):
            self.assertIs(gemini_service.sinhala_tts_voice(), gemini_service.piper_sinhala_tts)


if __name__ == "__main__":
    unittest.main()
