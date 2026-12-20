import io
import os
import unittest
import wave
from unittest.mock import patch

import requests
from flask import Flask

import auth_routes
from gemini_service import GeminiAPIError


def make_wav():
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(16000)
        wav_file.writeframes(b"\x00\x00" * 16000)
    return buffer.getvalue()


def _skip_auth(_app):
    return lambda fn: fn


class GeminiVoiceRouteTests(unittest.TestCase):
    def setUp(self):
        self.real_require_auth = auth_routes.require_auth
        self.patches = [
            patch.object(auth_routes, "require_auth", side_effect=_skip_auth),
            patch.object(auth_routes, "init_db"),
            patch.object(auth_routes, "_mark_stale_running_ingestions"),
        ]
        for active_patch in self.patches:
            active_patch.start()
            self.addCleanup(active_patch.stop)

        self.app = Flask(__name__)
        self.app.config.update(TESTING=True, SECRET_KEY="test-secret")
        auth_routes.register_auth_routes(self.app, mail=None)
        self.client = self.app.test_client()

    def test_voice_readiness_checks_gemini_configuration(self):
        with patch.dict(os.environ, {"GEMINI_API_KEY": "test-key", "STT_PROVIDER": "gemini"}):
            response = self.client.get("/api/auth/voice/ready")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), {"ready": True, "provider": "gemini"})

        with patch.dict(os.environ, {"STT_PROVIDER": "gemini"}, clear=True):
            response = self.client.get("/api/auth/voice/ready")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.get_json()["error"], "gemini_not_configured")

    def test_stt_preserves_contract_and_does_not_claim_confidence(self):
        transcript = "මට Fiber package එකක් ඕනේ."
        with (
            patch.dict(os.environ, {"GEMINI_API_KEY": "test-key", "STT_PROVIDER": "gemini"}),
            patch.object(auth_routes.gemini_service, "transcribe_audio", return_value=transcript) as transcribe,
        ):
            response = self.client.post(
                "/api/auth/voice/stt",
                data={
                    "language": "auto",
                    "audio": (io.BytesIO(make_wav()), "voice.wav", "audio/wav"),
                },
                content_type="multipart/form-data",
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.get_json(),
            {
                "text": transcript,
                "language": "mixed",
                # Sinhala mixed with English words is answered in Sinhala.
                "reply_language": "si",
                "language_source": "detected",
                "confidence": None,
                "low_confidence": True,
            },
        )
        self.assertEqual(transcribe.call_args.kwargs["mime_type"], "audio/wav")
        self.assertEqual(transcribe.call_args.kwargs["language_code"], None)

    def test_single_voice_mode_uses_one_gemini_voice_for_every_language(self):
        wav = make_wav()
        with (
            patch.dict(
                os.environ,
                {
                    "GEMINI_API_KEY": "test-key",
                    "TTS_PROVIDER": "gemini",
                    "GEMINI_TTS_VOICE": "single-voice",
                    "GEMINI_TTS_SINHALA_VOICE": "sinhala-voice",
                    "GEMINI_TTS_ENGLISH_VOICE": "english-voice",
                },
            ),
            patch.object(
                auth_routes.gemini_service,
                "synthesize_speech",
                return_value=(wav, "audio/wav"),
            ) as synthesize,
        ):
            for text in ("ආයුබෝවන්.", "Hello there.", "மட 10 GB package ekak ඕනේ."):
                response = self.client.post("/api/auth/voice/tts", json={"text": text, "voice": "other"})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.mimetype, "audio/wav")
                self.assertEqual(response.headers["X-Speech-Provider"], "gemini")
                self.assertEqual(response.data, wav)
                self.assertEqual(synthesize.call_args.kwargs["voice"], "single-voice")

    def test_sinhala_tts_endpoint_returns_local_piper_wav_without_changing_contract(self):
        wav = make_wav()
        with (
            patch.dict(os.environ, {"GEMINI_API_KEY": "test-key", "TTS_PROVIDER": "auto", "SINHALA_TTS_ENGINE": "piper"}),
            patch(
                "gemini_service.piper_sinhala_tts.synthesize",
                return_value=wav,
            ) as piper_synthesize,
            patch("gemini_service._SESSION.post") as gemini_request,
        ):
            response = self.client.post(
                "/api/auth/voice/tts",
                json={"text": "ආයුබෝවන්."},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "audio/wav")
        self.assertEqual(response.headers["X-Speech-Provider"], "piper")
        self.assertEqual(response.data, wav)
        piper_synthesize.assert_called_once_with("ආයුබෝවන්.")
        gemini_request.assert_not_called()

    def test_sinhala_reply_with_package_terms_is_logged_and_routed_to_piper(self):
        from contextlib import redirect_stdout

        output = io.StringIO()
        wav = make_wav()
        with (
            patch.dict(os.environ, {"GEMINI_API_KEY": "test-key", "TTS_PROVIDER": "auto", "SINHALA_TTS_ENGINE": "piper"}),
            patch(
                "gemini_service.piper_sinhala_tts.synthesize",
                return_value=wav,
            ) as piper_synthesize,
            patch("gemini_service._SESSION.post") as gemini_request,
            redirect_stdout(output),
        ):
            response = self.client.post(
                "/api/auth/voice/tts",
                json={"text": "SLT-MOBITEL Data Package එකක් 10 GB ඕනේ."},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["X-Speech-Provider"], "piper")
        self.assertIn("provider=piper language=mixed", output.getvalue())
        self.assertNotIn("Data Package", output.getvalue())
        piper_synthesize.assert_called_once_with("එස් එල් ටී මොබිටෙල් ඩේටා පැකේජ් එකක් 10 ජී බී ඕනේ.")
        gemini_request.assert_not_called()

    def test_tts_rate_limit_errors_are_user_friendly_and_do_not_leak_provider_details(self):
        with (
            patch.dict(os.environ, {"GEMINI_API_KEY": "test-key", "TTS_PROVIDER": "gemini"}),
            patch.object(
                auth_routes.gemini_service,
                "synthesize_speech",
                side_effect=GeminiAPIError(
                    "private provider detail",
                    status_code=429,
                    retry_after="2",
                ),
            ),
        ):
            response = self.client.post(
                "/api/auth/voice/tts",
                json={"text": "Hello."},
            )

        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.get_json()["error"], "gemini_rate_limited")
        self.assertEqual(response.headers["Retry-After"], "2")
        self.assertNotIn("private provider detail", response.get_data(as_text=True))

    def test_daily_tts_quota_is_classified_without_exposing_provider_details(self):
        with (
            patch.dict(os.environ, {"GEMINI_API_KEY": "test-key", "TTS_PROVIDER": "gemini"}),
            patch.object(
                auth_routes.gemini_service,
                "synthesize_speech",
                side_effect=GeminiAPIError(
                    "Rate limit exceeded: limit 10 requests per day on Free Tier.",
                    status_code=429,
                    retry_after="57315",
                    provider_code="too_many_requests",
                    provider_status="RESOURCE_EXHAUSTED",
                ),
            ),
        ):
            response = self.client.post("/api/auth/voice/tts", json={"text": "Hello."})

        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.get_json()["error"], "gemini_daily_quota_exceeded")
        self.assertIn("daily speech generation quota", response.get_json()["message"])
        self.assertEqual(response.headers["Retry-After"], "57315")
        self.assertNotIn("Free Tier", response.get_data(as_text=True))

    def test_text_without_letters_uses_local_english_voice(self):
        wav = make_wav()
        with (
            patch.dict(os.environ, {}, clear=True),
            patch("gemini_service.piper_english_tts.synthesize", return_value=wav) as piper_synthesize,
            patch("gemini_service._SESSION.post") as gemini_request,
        ):
            response = self.client.post("/api/auth/voice/tts", json={"text": "1500."})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["X-Speech-Provider"], "piper")
        piper_synthesize.assert_called_once_with("1500.")
        gemini_request.assert_not_called()

    def test_sinhala_with_english_words_uses_local_voice_without_gemini(self):
        wav = make_wav()
        with (
            patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}, clear=True),
            patch("gemini_service._SESSION.post") as gemini_request,
            patch("gemini_service.piper_sinhala_tts.synthesize", return_value=wav) as piper_synthesize,
        ):
            response = self.client.post("/api/auth/voice/tts", json={"text": "ඔබේ router එක restart කරන්න."})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["X-Speech-Provider"], "piper")
        piper_synthesize.assert_called_once_with("ඔබේ router එක restart කරන්න.")
        gemini_request.assert_not_called()

    def test_gemini_quota_falls_back_to_local_sinhala_voice(self):
        wav = make_wav()
        quota = GeminiAPIError("private provider detail", status_code=429, retry_after="57315")
        with (
            # Gemini chosen for Sinhala on purpose; its failure must still fall back locally.
            patch.dict(os.environ, {"GEMINI_API_KEY": "test-key", "SINHALA_TTS_ENGINE": "gemini"}, clear=True),
            patch.object(auth_routes.gemini_service, "synthesize_speech", side_effect=quota),
            patch("gemini_service.piper_sinhala_tts.synthesize", return_value=wav) as piper_synthesize,
        ):
            response = self.client.post(
                "/api/auth/voice/tts",
                json={"text": "මට superfast data package එකක් ඕනේ."},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "audio/wav")
        self.assertEqual(response.headers["X-Speech-Provider"], "piper")
        self.assertEqual(response.data, wav)
        piper_synthesize.assert_called_once_with("මට superfast ඩේටා පැකේජ් එකක් ඕනේ.")

    def test_gemini_timeout_falls_back_to_local_voice(self):
        wav = make_wav()
        with (
            patch.dict(os.environ, {"GEMINI_API_KEY": "test-key", "SINHALA_TTS_ENGINE": "gemini"}, clear=True),
            patch.object(auth_routes.gemini_service, "synthesize_speech", side_effect=requests.Timeout("slow")),
            patch("gemini_service.piper_sinhala_tts.synthesize", return_value=wav),
        ):
            response = self.client.post("/api/auth/voice/tts", json={"text": "මට superfast එකක් ඕනේ."})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["X-Speech-Provider"], "piper")

    def test_tamil_quota_error_is_returned_because_no_local_tamil_voice_exists(self):
        quota = GeminiAPIError("private provider detail", status_code=429, retry_after="2")
        with (
            patch.dict(os.environ, {"GEMINI_API_KEY": "test-key"}, clear=True),
            patch.object(auth_routes.gemini_service, "synthesize_speech", side_effect=quota),
            patch("gemini_service.piper_sinhala_tts.synthesize") as sinhala,
            patch("gemini_service.piper_english_tts.synthesize") as english,
        ):
            response = self.client.post("/api/auth/voice/tts", json={"text": "வணக்கம்."})

        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.get_json()["error"], "gemini_rate_limited")
        sinhala.assert_not_called()
        english.assert_not_called()

    def test_gemini_not_configured_uses_local_fallback(self):
        wav = make_wav()
        with (
            patch.dict(os.environ, {}, clear=True),
            patch("gemini_service.piper_sinhala_tts.synthesize", return_value=wav),
            patch("gemini_service._SESSION.post") as gemini_request,
        ):
            response = self.client.post("/api/auth/voice/tts", json={"text": "මට superfast එකක් ඕනේ."})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["X-Speech-Provider"], "piper")
        gemini_request.assert_not_called()

    def test_stt_rate_limit_response_includes_retry_after(self):
        with (
            patch.dict(os.environ, {"GEMINI_API_KEY": "test-key", "STT_PROVIDER": "gemini"}),
            patch.object(
                auth_routes.gemini_service,
                "transcribe_audio",
                side_effect=GeminiAPIError(
                    "Rate limit exceeded: limit 10 requests per day.",
                    status_code=429,
                    retry_after="57315",
                ),
            ),
        ):
            response = self.client.post(
                "/api/auth/voice/stt",
                data={"audio": (io.BytesIO(make_wav()), "voice.wav", "audio/wav")},
                content_type="multipart/form-data",
            )

        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.get_json()["error"], "gemini_daily_quota_exceeded")
        self.assertEqual(response.headers["Retry-After"], "57315")

    def test_voice_readiness_uses_local_whisper_without_a_gemini_key(self):
        with (
            patch.dict(os.environ, {}, clear=True),
            patch.object(auth_routes.whisper_stt, "is_installed", return_value=True),
        ):
            response = self.client.get("/api/auth/voice/ready")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), {"ready": True, "provider": "whisper"})

        with (
            patch.dict(os.environ, {}, clear=True),
            patch.object(auth_routes.whisper_stt, "is_installed", return_value=False),
        ):
            response = self.client.get("/api/auth/voice/ready")
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.get_json()["error"], "speech_model_unavailable")

    def test_stt_uses_local_whisper_by_default_and_keeps_contract(self):
        transcript = "මට Fiber package එකක් ඕනේ."
        result = {"text": transcript, "language": "si", "english_probability": None, "language_source": "chosen"}
        with (
            patch.dict(os.environ, {}, clear=True),
            patch.object(auth_routes.whisper_stt, "transcribe_detailed", return_value=result) as transcribe,
            patch.object(auth_routes.gemini_service, "transcribe_audio") as gemini_transcribe,
        ):
            response = self.client.post(
                "/api/auth/voice/stt",
                data={
                    "language": "si",
                    "audio": (io.BytesIO(make_wav()), "voice.wav", "audio/wav"),
                },
                content_type="multipart/form-data",
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.get_json(),
            {
                "text": transcript,
                "language": "si-LK",
                "reply_language": "si",
                "language_source": "chosen",
                "confidence": None,
                "low_confidence": True,
            },
        )
        self.assertEqual(transcribe.call_args.kwargs["language_code"], "si-LK")
        self.assertIsNone(transcribe.call_args.kwargs["fallback_language"])
        gemini_transcribe.assert_not_called()

    def _auto_stt(self, result, previous_language=None):
        data = {"language": "auto", "audio": (io.BytesIO(make_wav()), "voice.wav", "audio/wav")}
        if previous_language:
            data["previous_language"] = previous_language
        with (
            patch.dict(os.environ, {}, clear=True),
            patch.object(auth_routes.whisper_stt, "transcribe_detailed", return_value=result) as transcribe,
        ):
            response = self.client.post("/api/auth/voice/stt", data=data, content_type="multipart/form-data")
        self.assertEqual(response.status_code, 200)
        return response.get_json(), transcribe

    def test_auto_mode_answers_in_the_language_that_was_spoken(self):
        body, transcribe = self._auto_stt(
            {"text": "What packages do you have?", "language": "en", "english_probability": 0.9, "language_source": "detected"}
        )
        self.assertEqual(body["reply_language"], "en")
        self.assertEqual(body["language"], "en-US")
        self.assertIsNone(transcribe.call_args.kwargs["language_code"])

        body, _ = self._auto_stt(
            {"text": "මට අලුත් package එකක් ඕනෙ", "language": "si", "english_probability": 0.02, "language_source": "detected"},
            previous_language="en",
        )
        self.assertEqual(body["reply_language"], "si")

    def test_auto_mode_short_clip_keeps_the_previous_language(self):
        body, transcribe = self._auto_stt(
            {"text": "ok", "language": "si", "english_probability": None, "language_source": "previous"},
            previous_language="si",
        )
        self.assertEqual(transcribe.call_args.kwargs["fallback_language"], "si")
        self.assertEqual(body["reply_language"], "si")
        self.assertEqual(body["language_source"], "previous")

    def test_auto_mode_english_text_from_the_sinhala_model_is_answered_in_english(self):
        body, _ = self._auto_stt(
            {"text": "Can you hear me?", "language": "si", "english_probability": 0.2, "language_source": "detected"}
        )
        self.assertEqual(body["reply_language"], "en")

    def test_unknown_previous_language_is_ignored(self):
        _body, transcribe = self._auto_stt(
            {"text": "hello", "language": "en", "english_probability": 0.9, "language_source": "detected"},
            previous_language="fr",
        )
        self.assertIsNone(transcribe.call_args.kwargs["fallback_language"])

    def test_stt_whisper_failure_returns_controlled_error(self):
        with (
            patch.dict(os.environ, {}, clear=True),
            patch.object(
                auth_routes.whisper_stt,
                "transcribe_detailed",
                side_effect=RuntimeError("The local Whisper speech recognition model is not installed."),
            ),
        ):
            response = self.client.post(
                "/api/auth/voice/stt",
                data={"audio": (io.BytesIO(make_wav()), "voice.wav", "audio/wav")},
                content_type="multipart/form-data",
            )

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.get_json()["error"], "speech_model_unavailable")

    def test_english_tts_uses_local_piper_without_a_gemini_key(self):
        wav = make_wav()
        with (
            patch.dict(os.environ, {}, clear=True),
            patch("gemini_service.piper_english_tts.synthesize", return_value=wav) as piper_synthesize,
            patch("gemini_service._SESSION.post") as gemini_request,
        ):
            response = self.client.post("/api/auth/voice/tts", json={"text": "Hello, how can I help?"})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "audio/wav")
        self.assertEqual(response.headers["X-Speech-Provider"], "piper")
        self.assertEqual(response.data, wav)
        piper_synthesize.assert_called_once_with("Hello, how can I help?")
        gemini_request.assert_not_called()

    def test_local_piper_failure_returns_controlled_error(self):
        with (
            patch.dict(os.environ, {"TTS_PROVIDER": "auto", "SINHALA_TTS_ENGINE": "piper"}, clear=True),
            patch(
                "gemini_service.piper_english_tts.synthesize",
                side_effect=RuntimeError("The local Piper English voice model is not installed."),
            ),
        ):
            response = self.client.post("/api/auth/voice/tts", json={"text": "Hello."})

        self.assertEqual(response.status_code, 502)
        self.assertEqual(response.get_json()["error"], "speech_synthesis_failed")
        self.assertNotIn("Gemini", response.get_json()["message"])

    def test_tts_stream_sends_gemini_pcm_while_it_is_generated(self):
        env = {"GEMINI_API_KEY": "test-key", "ENGLISH_TTS_PROVIDER": "gemini"}
        with (
            patch.dict(os.environ, env, clear=True),
            patch.object(auth_routes.gemini_service, "stream_speech", return_value=iter([b"\x01\x00", b"\x02\x00"])) as stream,
        ):
            response = self.client.post("/api/auth/voice/tts-stream", json={"text": "Sure, happy to help!"})
            body = response.get_data()

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.content_type.startswith("audio/l16"))
        self.assertEqual(response.headers["X-Speech-Provider"], "gemini")
        self.assertEqual(response.headers["X-Audio-Sample-Rate"], "24000")
        self.assertEqual(body, b"\x01\x00\x02\x00")
        self.assertEqual(stream.call_args.kwargs["text"], "Sure, happy to help!")

    def test_tts_stream_uses_the_whole_file_route_for_local_voices(self):
        wav = make_wav()
        with (
            patch.dict(os.environ, {}, clear=True),
            patch("gemini_service.piper_english_tts.synthesize", return_value=wav),
            patch.object(auth_routes.gemini_service, "stream_speech") as stream,
        ):
            response = self.client.post("/api/auth/voice/tts-stream", json={"text": "Hello, how can I help?"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, "audio/wav")
        self.assertEqual(response.headers["X-Speech-Provider"], "piper")
        stream.assert_not_called()

    def test_tts_stream_falls_back_to_the_local_voice_when_gemini_refuses(self):
        wav = make_wav()
        env = {"GEMINI_API_KEY": "test-key", "ENGLISH_TTS_PROVIDER": "gemini", "TTS_PROVIDER": "auto"}
        with (
            patch.dict(os.environ, env, clear=True),
            patch.object(
                auth_routes.gemini_service,
                "stream_speech",
                side_effect=GeminiAPIError("quota", status_code=429),
            ),
            patch("gemini_service.piper_english_tts.synthesize", return_value=wav),
        ):
            response = self.client.post("/api/auth/voice/tts-stream", json={"text": "Hello there."})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["X-Speech-Provider"], "piper")
        self.assertEqual(response.data, wav)

    def test_voice_endpoints_remain_authenticated(self):
        app = Flask("auth_required_voice_routes")
        app.config.update(TESTING=True, SECRET_KEY="test-secret")
        with (
            patch.object(auth_routes, "require_auth", new=self.real_require_auth),
            patch.object(auth_routes, "init_db"),
            patch.object(auth_routes, "_mark_stale_running_ingestions"),
        ):
            auth_routes.register_auth_routes(app, mail=None)

        response = app.test_client().get("/api/auth/voice/ready")
        self.assertEqual(response.status_code, 401)


if __name__ == "__main__":
    unittest.main()
