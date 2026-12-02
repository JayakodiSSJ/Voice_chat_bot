import os
import unittest
from unittest.mock import patch

import voice_warmup


class VoiceWarmupTests(unittest.TestCase):
    def test_warm_up_loads_whisper_and_both_voices(self):
        with (
            patch("whisper_stt_service.stt_provider", return_value="whisper"),
            patch("whisper_stt_service.whisper_stt.is_installed", return_value=True),
            patch("whisper_stt_service.whisper_stt.warm_up") as whisper_warm_up,
            patch("piper_tts_service.piper_sinhala_tts.is_installed", return_value=True),
            patch("piper_tts_service.piper_sinhala_tts.synthesize") as sinhala,
            patch("piper_tts_service.piper_english_tts.is_installed", return_value=True),
            patch("piper_tts_service.piper_english_tts.synthesize") as english,
        ):
            voice_warmup._warm_up()
        whisper_warm_up.assert_called_once()
        sinhala.assert_called_once()
        english.assert_called_once()

    def test_a_failing_model_does_not_stop_the_others(self):
        with (
            patch("whisper_stt_service.stt_provider", return_value="whisper"),
            patch("whisper_stt_service.whisper_stt.is_installed", return_value=True),
            patch("whisper_stt_service.whisper_stt.warm_up", side_effect=RuntimeError("no GPU")),
            patch("piper_tts_service.piper_sinhala_tts.is_installed", return_value=True),
            patch("piper_tts_service.piper_sinhala_tts.synthesize") as sinhala,
            patch("piper_tts_service.piper_english_tts.is_installed", return_value=False),
        ):
            voice_warmup._warm_up()
        sinhala.assert_called_once()

    def test_can_be_disabled(self):
        with patch.dict(os.environ, {"VOICE_PRELOAD": "false"}), patch("voice_warmup.threading.Thread") as thread:
            self.assertIsNone(voice_warmup.start_voice_warmup())
        thread.assert_not_called()


if __name__ == "__main__":
    unittest.main()
