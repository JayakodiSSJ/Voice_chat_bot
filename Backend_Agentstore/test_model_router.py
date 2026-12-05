import os
import unittest
from unittest.mock import patch

from model_router import ModelRouter


class ModelRouterTests(unittest.TestCase):
    def test_small_model_defaults_to_supported_model(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(ModelRouter().small_model(), "gpt-4o-mini")

    def test_deprecated_model_configuration_uses_replacement(self):
        with patch.dict(
            os.environ,
            {
                "OPENAI_SMALL_MODEL": "gpt-4.1-nano",
                "OPENAI_DEFAULT_MODEL": "gpt-4.1-nano",
            },
            clear=True,
        ):
            router = ModelRouter()
            self.assertEqual(router.small_model(), "gpt-4o-mini")
            self.assertEqual(router.default_model(), "gpt-4o-mini")

    def test_sinhala_voice_answers_can_use_their_own_model(self):
        with patch.dict(os.environ, {"OPENAI_SMALL_MODEL": "gpt-4o-mini"}, clear=True):
            self.assertEqual(ModelRouter().choose("sinhala_voice_answer"), "gpt-4o-mini")
        with patch.dict(
            os.environ, {"OPENAI_SMALL_MODEL": "gpt-4o-mini", "OPENAI_SINHALA_VOICE_MODEL": "gpt-4o"}, clear=True
        ):
            router = ModelRouter()
            self.assertEqual(router.choose("sinhala_voice_answer"), "gpt-4o")
            self.assertEqual(router.choose("agent_answer"), "gpt-4o-mini")


if __name__ == "__main__":
    unittest.main()
