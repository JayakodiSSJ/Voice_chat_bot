import os
import unittest
from unittest.mock import Mock, patch

from flask import Flask

import auth_routes
import gemini_live_service as live


def api_response(data, *, status_code=200):
    response = Mock()
    response.ok = 200 <= status_code < 300
    response.status_code = status_code
    response.headers = {}
    response.json.return_value = data
    return response


class GeminiLiveServiceTests(unittest.TestCase):
    def test_live_needs_a_key_and_can_be_switched_off(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertFalse(live.live_enabled())
        with patch.dict(os.environ, {"GEMINI_API_KEY": "k"}, clear=True):
            self.assertTrue(live.live_enabled())
        with patch.dict(os.environ, {"GEMINI_API_KEY": "k", "GEMINI_LIVE_ENABLED": "false"}, clear=True):
            self.assertFalse(live.live_enabled())

    def test_voice_is_male_by_default_and_follows_prebuilt_speech_voice(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(live.live_voice(), "Charon")
        with patch.dict(os.environ, {"GEMINI_TTS_VOICE": "Orus"}, clear=True):
            self.assertEqual(live.live_voice(), "Orus")
        # A designed speech voice id is not a Live prebuilt voice name.
        with patch.dict(os.environ, {"GEMINI_TTS_VOICE": "voice_abc123"}, clear=True):
            self.assertEqual(live.live_voice(), "Charon")
        with patch.dict(os.environ, {"GEMINI_TTS_VOICE": "voice_abc123", "GEMINI_LIVE_VOICE": "Fenrir"}, clear=True):
            self.assertEqual(live.live_voice(), "Fenrir")

    def test_setup_has_audio_male_voice_transcripts_resumption_and_blocking_search(self):
        with patch.dict(os.environ, {}, clear=True):
            setup = live.build_setup(instructions="Be friendly.", has_knowledge_base=True)
        self.assertEqual(setup["model"], "models/gemini-3.8-live")
        self.assertEqual(setup["generationConfig"]["responseModalities"], ["AUDIO"])
        self.assertEqual(
            setup["generationConfig"]["speechConfig"]["voiceConfig"]["prebuiltVoiceConfig"]["voiceName"], "Charon"
        )
        self.assertEqual(setup["systemInstruction"]["parts"][0]["text"], "Be friendly.")
        self.assertEqual(setup["inputAudioTranscription"], {})
        self.assertEqual(setup["outputAudioTranscription"], {})
        self.assertIn("sessionResumption", setup)
        self.assertIn("slidingWindow", setup["contextWindowCompression"])
        self.assertEqual(setup["realtimeInputConfig"]["automaticActivityDetection"]["silenceDurationMs"], 600)
        declaration = setup["tools"][0]["functionDeclarations"][0]
        self.assertEqual(declaration["name"], "search_documents")
        self.assertEqual(declaration["behavior"], "BLOCKING")
        self.assertEqual(declaration["parameters"]["required"], ["query"])

        no_kb = live.build_setup(instructions="x", has_knowledge_base=False)
        self.assertNotIn("tools", no_kb)

    def test_instructions_require_search_and_handle_languages(self):
        text = live.live_instructions("BASE", has_knowledge_base=True, language=None)
        self.assertTrue(text.startswith("BASE"))
        self.assertIn("call search_documents and answer only from its results", text)
        self.assertIn("Singlish", text)
        self.assertIn("Never use any other language", text)
        self.assertIn("always reply in friendly spoken Sinhala", live.live_instructions("B", has_knowledge_base=True, language="si"))
        self.assertIn("always reply in casual, friendly English", live.live_instructions("B", has_knowledge_base=True, language="en"))
        self.assertIn("no documents assigned", live.live_instructions("B", has_knowledge_base=False, language=None))

    def test_auto_mode_gets_the_full_sinhala_and_english_speaking_rules(self):
        from custom_agent_chat_service import custom_agent_chat_service

        rules = custom_agent_chat_service.voice_language_rules()
        text = live.live_instructions(
            "BASE", has_knowledge_base=True, language=None,
            sinhala_rules=rules["si"], english_rules=rules["en"],
        )
        self.assertIn("When the person speaks Sinhala, Singlish or Sinhala mixed with English", text)
        self.assertIn("ඔයා, never ඔබ", text)
        self.assertIn("Keep in English any word people normally say in English", text)
        self.assertIn("When the person speaks English", text)
        self.assertIn("casual, natural spoken English", text)
        # A locked language gets only its own rule.
        locked = live.live_instructions("B", has_knowledge_base=True, language="en",
                                        sinhala_rules=rules["si"], english_rules=rules["en"])
        self.assertNotIn("ඔයා, never ඔබ", locked)

    def test_earlier_turns_are_remembered_in_a_new_call(self):
        history = [
            {"role": "user", "content": "මට fiber package එකක් ගැන දැනගන්න ඕනෙ"},
            {"role": "assistant", "content": "හරි, fiber packages තුනක් තියෙනවා."},
            {"role": "system", "content": "ignored"},
            "not a turn",
        ]
        text = live.live_instructions("B", has_knowledge_base=True, language=None, history=history)
        self.assertIn("Conversation so far in this chat", text)
        self.assertIn("Person: මට fiber package එකක් ගැන දැනගන්න ඕනෙ", text)
        self.assertIn("You: හරි, fiber packages තුනක් තියෙනවා.", text)
        self.assertNotIn("ignored", text)
        long_history = [{"role": "user", "content": f"q{i}"} for i in range(30)]
        trimmed = live.live_instructions("B", has_knowledge_base=False, language=None, history=long_history)
        self.assertNotIn("Person: q17", trimmed)
        self.assertIn("Person: q29", trimmed)
        self.assertNotIn("Conversation so far", live.live_instructions("B", has_knowledge_base=False, language=None))

    def test_token_is_single_use_short_lived_and_locked_to_the_model(self):
        with patch.dict(os.environ, {"GEMINI_API_KEY": "secret"}, clear=True), patch(
            "gemini_live_service._SESSION.post", return_value=api_response({"name": "auth_tokens/abc"})
        ) as post:
            token = live.create_session_token()
        self.assertEqual(token["token"], "auth_tokens/abc")
        body = post.call_args.kwargs["json"]
        self.assertEqual(body["uses"], 1)
        self.assertEqual(body["liveConnectConstraints"], {"model": "models/gemini-3.8-live"})
        self.assertTrue(body["expireTime"].endswith("Z"))
        self.assertEqual(post.call_args.kwargs["headers"]["x-goog-api-key"], "secret")

    def test_token_falls_back_without_the_constraint_and_reports_errors(self):
        with patch.dict(os.environ, {"GEMINI_API_KEY": "secret"}, clear=True), patch(
            "gemini_live_service._SESSION.post",
            side_effect=[api_response({"error": {"message": "bad field"}}, status_code=400), api_response({"name": "auth_tokens/x"})],
        ) as post:
            self.assertEqual(live.create_session_token()["token"], "auth_tokens/x")
        self.assertNotIn("liveConnectConstraints", post.call_args_list[1].kwargs["json"])

        with patch.dict(os.environ, {"GEMINI_API_KEY": "secret"}, clear=True), patch(
            "gemini_live_service._SESSION.post", return_value=api_response({"error": {"message": "quota"}}, status_code=429)
        ):
            with self.assertRaises(live.GeminiAPIError) as error:
                live.create_session_token()
        self.assertEqual(error.exception.status_code, 429)

        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(RuntimeError):
                live.create_session_token()


class GeminiLiveRouteTests(unittest.TestCase):
    def _app(self, *, skip_auth):
        app = Flask(f"live_routes_{skip_auth}")
        app.config.update(TESTING=True, SECRET_KEY="test-secret")
        patches = [patch.object(auth_routes, "init_db"), patch.object(auth_routes, "_mark_stale_running_ingestions")]
        if skip_auth:
            patches.append(patch.object(auth_routes, "require_auth", side_effect=lambda _app: (lambda fn: fn)))
        for active in patches:
            active.start()
            self.addCleanup(active.stop)
        auth_routes.register_auth_routes(app, mail=None)
        return app.test_client()

    def test_live_routes_require_login(self):
        client = self._app(skip_auth=False)
        for path in ("/api/auth/voice/live/session", "/api/auth/voice/live/search", "/api/auth/voice/live/turn"):
            self.assertEqual(client.post(path, json={}).status_code, 401, path)

    def test_session_is_unavailable_without_a_gemini_key(self):
        client = self._app(skip_auth=True)
        with patch.dict(os.environ, {}, clear=True):
            response = client.post("/api/auth/voice/live/session", json={"agent_id": 1})
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.get_json()["error"], "live_unavailable")


if __name__ == "__main__":
    unittest.main()
