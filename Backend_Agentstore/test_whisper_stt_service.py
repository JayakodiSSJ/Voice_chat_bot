import io
import os
import sys
import tempfile
import unittest
import wave
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock, patch

from whisper_stt_service import (
    WhisperSTT,
    auto_languages,
    collapse_repeated_phrases,
    stt_provider,
    whisper_device,
)


import numpy as np

DECODED_AUDIO = np.zeros(16000, dtype=np.float32)  # one second, as faster-whisper decodes it


def make_wav(duration_seconds=1, sample_rate=16000):
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(sample_rate)
        wav_file.writeframes(b"\x00\x00" * sample_rate * duration_seconds)
    return buffer.getvalue()


def fake_model(texts, language_probabilities=None):
    model = MagicMock()
    model.transcribe.return_value = (
        (SimpleNamespace(text=text) for text in texts),
        SimpleNamespace(language="si"),
    )
    probabilities = language_probabilities or [("en", 0.6), ("si", 0.3)]
    model.detect_language.return_value = (probabilities[0][0], probabilities[0][1], probabilities)
    return model


class RepeatedPhraseTests(unittest.TestCase):
    def test_decoder_loops_are_collapsed(self):
        self.assertEqual(
            collapse_repeated_phrases("මේ දවස් සබඳින් වටින් වටින් වටින් වටින් වටින් �"),
            "මේ දවස් සබඳින් වටින්",
        )
        self.assertEqual(collapse_repeated_phrases("a b a b a b c"), "a b c")

    def test_loops_inside_a_word_are_collapsed_but_numbers_are_kept(self):
        self.assertEqual(collapse_repeated_phrases("අලෝ හෝ යින්ද්ද්ද්ද්ද්ද්ද්"), "අලෝ හෝ යින්ද්")
        self.assertEqual(collapse_repeated_phrases("Call 0112222222 now"), "Call 0112222222 now")
        self.assertEqual(collapse_repeated_phrases("Mississippi"), "Mississippi")

    def test_normal_reduplication_is_kept(self):
        self.assertEqual(collapse_repeated_phrases("හෙමින් හෙමින් යන්න"), "හෙමින් හෙමින් යන්න")
        self.assertEqual(collapse_repeated_phrases("I think that that is fine"), "I think that that is fine")


class WhisperSTTTests(unittest.TestCase):
    def setUp(self):
        # Decoding needs PyAV; the fake models only need a placeholder array.
        decode = patch.object(WhisperSTT, "_decode_audio", return_value=DECODED_AUDIO)
        decode.start()
        self.addCleanup(decode.stop)
        # No separate language-detection model unless a test provides one.
        detector_path = patch.dict(os.environ, {"WHISPER_LID_MODEL_PATH": "/missing/whisper-lid"})
        detector_path.start()
        self.addCleanup(detector_path.stop)

    def test_provider_defaults_to_local_whisper(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(stt_provider(), "whisper")
        with patch.dict(os.environ, {"STT_PROVIDER": "gemini"}):
            self.assertEqual(stt_provider(), "gemini")
        with patch.dict(os.environ, {"STT_PROVIDER": "unknown"}):
            self.assertEqual(stt_provider(), "whisper")

    def test_transcription_joins_segments_and_maps_language_code(self):
        service = WhisperSTT()
        service._model = fake_model([" මට Fiber ", "", " package එකක් ඕනේ. "])

        result = service.transcribe(make_wav(), language_code="si-LK")

        self.assertEqual(result, "මට Fiber package එකක් ඕනේ.")
        kwargs = service._model.transcribe.call_args.kwargs
        self.assertEqual(kwargs["language"], "si")
        self.assertIsNone(kwargs["hotwords"])
        self.assertEqual(kwargs["temperature"], 0.0)
        # Repeated 3-gram blocking garbles Sinhala byte tokens, so it is off for Sinhala.
        self.assertEqual(kwargs["no_repeat_ngram_size"], 0)
        self.assertTrue(kwargs["vad_filter"])

    def test_package_hints_are_off_by_default(self):
        service = WhisperSTT()
        service._model = fake_model(["Fiber"])

        with patch.dict(os.environ, {"WHISPER_HOTWORDS": ""}):
            service.transcribe(make_wav(), language_code="en-US")
        self.assertIsNone(service._model.transcribe.call_args.kwargs["hotwords"])
        self.assertEqual(service._model.transcribe.call_args.kwargs["no_repeat_ngram_size"], 3)

    def test_english_package_hints_can_be_enabled(self):
        service = WhisperSTT()
        service._model = fake_model(["Fiber"])

        with patch.dict(os.environ, {"WHISPER_HOTWORDS": "true"}):
            service.transcribe(make_wav(), language_code="en-US")
        self.assertIn("SLT-MOBITEL", service._model.transcribe.call_args.kwargs["hotwords"])

    def test_transcript_too_long_for_the_recording_is_dropped(self):
        service = WhisperSTT()
        # One second of audio cannot hold this many words.
        service._model = fake_model(["4G 5G 4G 3G 4K 4K 5G 3K 4T 4K 3K 5T 4T 3K 3T 116 136"])
        self.assertEqual(service.transcribe(make_wav(), language_code="en-US"), "")

        service._model = fake_model(["What do you know about SLT?"])
        self.assertEqual(service.transcribe(make_wav(), language_code="en-US"), "What do you know about SLT?")

    def test_auto_language_only_picks_sinhala_or_english(self):
        service = WhisperSTT()
        # Unrestricted detection would pick Hindi or Urdu here.
        service._model = fake_model(["මට"], [("hi", 0.5), ("ur", 0.3), ("si", 0.1), ("en", 0.05)])

        with patch.dict(os.environ, {"WHISPER_AUTO_LANGUAGES": ""}):
            self.assertEqual(service.transcribe(make_wav()), "මට")
        kwargs = service._model.transcribe.call_args.kwargs
        self.assertEqual(kwargs["language"], "si")
        self.assertIsNone(kwargs["hotwords"])
        self.assertIs(service._model.transcribe.call_args.args[0], DECODED_AUDIO)

    def test_auto_english_is_detected(self):
        service = WhisperSTT()
        service._model = fake_model(["Hello"], [("en", 0.9), ("si", 0.01)])

        service.transcribe(make_wav())
        kwargs = service._model.transcribe.call_args.kwargs
        self.assertEqual(kwargs["language"], "en")

    def test_detector_finds_english_the_sinhala_model_mislabels(self):
        service = WhisperSTT()
        # The Sinhala fine-tune hears accented English as Sinhala.
        service._model = fake_model(["Hello, can you hear me?"], [("si", 0.97), ("en", 0.002)])
        service._detector = fake_model([], [("en", 0.6), ("cy", 0.1), ("si", 0.0)])

        with patch.dict(os.environ, {"WHISPER_AUTO_LANGUAGES": ""}):
            service.transcribe(make_wav())
        self.assertEqual(service._model.transcribe.call_args.kwargs["language"], "en")
        service._model.detect_language.assert_not_called()

    def test_sinhala_stays_sinhala_when_the_detector_is_unsure_about_english(self):
        service = WhisperSTT()
        service._model = fake_model(["මට"], [("si", 0.7), ("en", 0.0)])
        # Noisy Sinhala: the stock model guesses Hindi and gives English only a little.
        service._detector = fake_model([], [("hi", 0.4), ("en", 0.07), ("si", 0.02)])

        with patch.dict(os.environ, {"WHISPER_AUTO_LANGUAGES": ""}):
            service.transcribe(make_wav())
        self.assertEqual(service._model.transcribe.call_args.kwargs["language"], "si")

    def test_speech_model_picks_among_the_other_languages(self):
        service = WhisperSTT()
        service._model = fake_model(["x"], [("ta", 0.6), ("si", 0.3), ("en", 0.0)])
        service._detector = fake_model([], [("hi", 0.5), ("en", 0.1)])

        with patch.dict(os.environ, {"WHISPER_AUTO_LANGUAGES": "si,en,ta"}):
            service.transcribe(make_wav())
        self.assertEqual(service._model.transcribe.call_args.kwargs["language"], "ta")

    def test_detailed_result_reports_the_language_used(self):
        service = WhisperSTT()
        service._model = fake_model(["Hello"])
        service._detector = fake_model([], [("en", 0.8), ("si", 0.01)])

        result = service.transcribe_detailed(make_wav())
        self.assertEqual(result["text"], "Hello")
        self.assertEqual(result["language"], "en")
        self.assertEqual(result["language_source"], "detected")
        self.assertAlmostEqual(result["english_probability"], 0.8)

        result = service.transcribe_detailed(make_wav(), language_code="si-LK")
        self.assertEqual((result["language"], result["language_source"]), ("si", "chosen"))

    def test_short_clip_keeps_the_previous_language(self):
        service = WhisperSTT()
        service._model = fake_model(["ok"])
        service._detector = fake_model([], [("en", 0.9)])
        quarter_second = np.zeros(4000, dtype=np.float32)

        with patch("whisper_stt_service._vad_speech", return_value=quarter_second):
            result = service.transcribe_detailed(make_wav(), fallback_language="si")
        self.assertEqual((result["language"], result["language_source"]), ("si", "previous"))
        self.assertEqual(service._model.transcribe.call_args.kwargs["language"], "si")
        service._detector.detect_language.assert_not_called()

    def test_short_clip_without_a_previous_language_is_still_detected(self):
        service = WhisperSTT()
        service._model = fake_model(["ok"])
        service._detector = fake_model([], [("en", 0.9)])

        with patch("whisper_stt_service._vad_speech", return_value=np.zeros(4000, dtype=np.float32)):
            result = service.transcribe_detailed(make_wav())
        self.assertEqual((result["language"], result["language_source"]), ("en", "detected"))

    def test_borderline_english_score_keeps_the_previous_language(self):
        service = WhisperSTT()
        service._model = fake_model(["x"])
        service._detector = fake_model([], [("en", 0.35)])  # threshold 0.3, margin 0.1

        with patch("whisper_stt_service._vad_speech", return_value=DECODED_AUDIO):
            result = service.transcribe_detailed(make_wav(), fallback_language="si")
            self.assertEqual((result["language"], result["language_source"]), ("si", "previous"))
            # A clear English score switches even after a Sinhala turn.
            service._detector = fake_model([], [("en", 0.8)])
            result = service.transcribe_detailed(make_wav(), fallback_language="si")
            self.assertEqual((result["language"], result["language_source"]), ("en", "detected"))

    def test_fallback_outside_the_auto_languages_is_ignored(self):
        service = WhisperSTT()
        service._model = fake_model(["x"], [("si", 0.9), ("en", 0.01)])
        with patch("whisper_stt_service._vad_speech", return_value=np.zeros(4000, dtype=np.float32)):
            result = service.transcribe_detailed(make_wav(), fallback_language="fr-FR")
        self.assertEqual((result["language"], result["language_source"]), ("si", "detected"))

    def test_missing_detector_falls_back_to_the_speech_model(self):
        service = WhisperSTT()
        self.assertIsNone(service._load_detector())

    def test_explicit_language_skips_detection(self):
        service = WhisperSTT()
        service._model = fake_model(["Hello"])

        service.transcribe(make_wav(), language_code="en-US")
        service._model.detect_language.assert_not_called()

    def test_auto_languages_are_configurable(self):
        with patch.dict(os.environ, {"WHISPER_AUTO_LANGUAGES": ""}):
            self.assertEqual(auto_languages(), ("si", "en"))
        with patch.dict(os.environ, {"WHISPER_AUTO_LANGUAGES": " SI, en ,ta "}):
            self.assertEqual(auto_languages(), ("si", "en", "ta"))
        service = WhisperSTT()
        service._model = fake_model(["x"])
        with patch.dict(os.environ, {"WHISPER_AUTO_LANGUAGES": "si"}):
            service.transcribe(make_wav())
        self.assertEqual(service._model.transcribe.call_args.kwargs["language"], "si")
        service._model.detect_language.assert_not_called()

    def test_invalid_audio_is_rejected_before_transcription(self):
        service = WhisperSTT()
        service._model = fake_model(["unused"])

        with self.assertRaises(ValueError):
            service.transcribe(b"")
        with self.assertRaises(ValueError):
            service.transcribe(b"not a wav file at all, definitely not RIFF data")
        with self.assertRaisesRegex(ValueError, "30 second"):
            service.transcribe(make_wav(duration_seconds=31))
        service._model.transcribe.assert_not_called()

    def test_missing_model_fails_with_controlled_error(self):
        service = WhisperSTT()
        with (
            patch.dict(os.environ, {"WHISPER_MODEL_PATH": "/missing/whisper"}),
            self.assertRaisesRegex(RuntimeError, "model is not installed"),
        ):
            service.transcribe(make_wav())

    def test_model_is_loaded_once_from_configured_path(self):
        with tempfile.TemporaryDirectory() as model_dir:
            with open(os.path.join(model_dir, "model.bin"), "wb") as model_file:
                model_file.write(b"model")

            fake_module = ModuleType("faster_whisper")
            fake_module.WhisperModel = MagicMock(side_effect=lambda *a, **k: fake_model(["Hi"]))
            service = WhisperSTT()
            with (
                patch.dict(os.environ, {"WHISPER_MODEL_PATH": model_dir, "WHISPER_DEVICE": "cpu"}),
                patch.dict(sys.modules, {"faster_whisper": fake_module}),
            ):
                self.assertTrue(service.is_installed())
                service.transcribe(make_wav())
                service._model.transcribe.return_value = (
                    iter([SimpleNamespace(text="Again")]),
                    SimpleNamespace(language="en"),
                )
                self.assertEqual(service.transcribe(make_wav()), "Again")

        fake_module.WhisperModel.assert_called_once()
        self.assertEqual(fake_module.WhisperModel.call_args.args[0], model_dir)
        self.assertEqual(fake_module.WhisperModel.call_args.kwargs["device"], "cpu")

    def _load_with_device(self, device_env, model_factory):
        with tempfile.TemporaryDirectory() as model_dir:
            open(os.path.join(model_dir, "model.bin"), "wb").close()
            fake_module = ModuleType("faster_whisper")
            fake_module.WhisperModel = MagicMock(side_effect=model_factory)
            with (
                patch.dict(os.environ, {"WHISPER_MODEL_PATH": model_dir, "WHISPER_DEVICE": device_env}),
                patch.dict(sys.modules, {"faster_whisper": fake_module}),
            ):
                WhisperSTT()._load_model()
        return fake_module.WhisperModel

    def test_gpu_is_used_when_selected(self):
        model_class = self._load_with_device("cuda", lambda *a, **k: fake_model(["Hi"]))
        model_class.assert_called_once()
        self.assertEqual(model_class.call_args.kwargs["device"], "cuda")
        self.assertEqual(model_class.call_args.kwargs["compute_type"], "float16")

    def test_falls_back_to_cpu_when_the_gpu_fails(self):
        def factory(*_args, **kwargs):
            if kwargs["device"] == "cuda":
                raise RuntimeError("libcublas.so.12 not found")
            return fake_model(["Hi"])

        model_class = self._load_with_device("cuda", factory)
        self.assertEqual([c.kwargs["device"] for c in model_class.call_args_list], ["cuda", "cpu"])

    def test_auto_device_uses_cpu_without_cuda(self):
        fake_ct2 = ModuleType("ctranslate2")
        fake_ct2.get_cuda_device_count = lambda: 0
        with patch.dict(os.environ, {"WHISPER_DEVICE": "auto"}), patch.dict(sys.modules, {"ctranslate2": fake_ct2}):
            self.assertEqual(whisper_device(), "cpu")
        fake_ct2.get_cuda_device_count = lambda: 1
        with patch.dict(os.environ, {"WHISPER_DEVICE": ""}), patch.dict(sys.modules, {"ctranslate2": fake_ct2}):
            self.assertEqual(whisper_device(), "cuda")


if __name__ == "__main__":
    unittest.main()
