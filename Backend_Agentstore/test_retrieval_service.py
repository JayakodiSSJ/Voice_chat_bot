import os
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from retrieval_service import RetrievalService


def point(point_id, score, text):
    return SimpleNamespace(id=point_id, score=score, payload={"text": text})


class RetrievalTranslationTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {"OPENAI_API_KEY": "test-key", "KB_MIN_SIMILARITY_SCORE": "0.60"})
        env.start()
        self.addCleanup(env.stop)
        self.service = RetrievalService()
        self.service.client = MagicMock()
        self.service.client.scroll.return_value = ([], None)

    def test_sinhala_question_is_also_searched_in_english_and_results_merged(self):
        # The Sinhala vector finds the package chunk below the floor; the English one above it.
        by_vector = {
            "si": [point("pkg", 0.41, "Fiber package Rs. 2500"), point("menu", 0.62, "Main menu")],
            "en": [point("pkg", 0.78, "Fiber package Rs. 2500"), point("tv", 0.55, "PEO TV")],
        }
        self.service.client.search.side_effect = lambda **kw: by_vector[kw["query_vector"]]
        with (
            patch("retrieval_service.openai_service.call_text", return_value="I want to know about fiber packages") as translate,
            patch(
                "retrieval_service.openai_service.create_embeddings",
                side_effect=lambda **kw: ["en"] if kw["inputs"][0].isascii() else ["si"],
            ) as embed,
        ):
            points = self.service.search_points(
                company_id=3, agent_id=3, question="මට ෆයිබර් පැකේජ ගැන දැනගන්න ඕනේ", top_k=5
            )

        translate.assert_called_once()
        sent = [call.kwargs["inputs"] for call in embed.call_args_list]
        self.assertIn(["I want to know about fiber packages"], sent)
        self.assertEqual([(p.id, p.score) for p in points], [("pkg", 0.78), ("menu", 0.62)])

    def test_confident_original_match_does_not_wait_for_translation(self):
        import threading

        release = threading.Event()

        def slow_translation(**kwargs):
            release.wait(5)
            return "fiber packages"

        self.service.client.search.return_value = [point("pkg", 0.9, "Fiber package")]
        with (
            patch("retrieval_service.openai_service.call_text", side_effect=slow_translation),
            patch("retrieval_service.openai_service.create_embeddings", return_value=["si"]),
        ):
            try:
                points = self.service.search_points(company_id=3, agent_id=3, question="ෆයිබර් පැකේජ")
            finally:
                release.set()
        self.assertEqual([p.id for p in points], ["pkg"])

    def test_english_question_is_not_translated(self):
        self.service.client.search.return_value = [point("pkg", 0.8, "Fiber")]
        with (
            patch("retrieval_service.openai_service.call_text") as translate,
            patch("retrieval_service.openai_service.create_embeddings", return_value=["en"]) as embed,
        ):
            points = self.service.search_points(company_id=3, agent_id=3, question="Fiber packages?")

        translate.assert_not_called()
        self.assertEqual(embed.call_args.kwargs["inputs"], ["Fiber packages?"])
        self.assertEqual([p.id for p in points], ["pkg"])

    def test_failed_translation_still_searches_the_original_question(self):
        self.service.client.search.return_value = [point("pkg", 0.7, "Fiber")]
        with (
            patch("retrieval_service.openai_service.call_text", side_effect=RuntimeError("timeout")),
            patch("retrieval_service.openai_service.create_embeddings", return_value=["si"]) as embed,
        ):
            points = self.service.search_points(company_id=3, agent_id=3, question="ෆයිබර් පැකේජ")

        self.assertEqual(embed.call_args.kwargs["inputs"], ["ෆයිබර් පැකේජ"])
        self.assertEqual([p.id for p in points], ["pkg"])

    def test_translation_is_given_the_agents_document_titles_and_terms(self):
        self.service.client.scroll.return_value = (
            [
                SimpleNamespace(payload={"document_title": "Guide.pdf", "text": "Delivery orders: delivery takes 3 days."}),
                SimpleNamespace(payload={"document_title": "Guide.pdf", "text": "Track your delivery and the order online."}),
            ],
            None,
        )
        self.service.client.search.return_value = [point("doc", 0.3, "Delivery")]
        with (
            patch("retrieval_service.openai_service.call_text", return_value="How long does delivery take?") as translate,
            patch("retrieval_service.openai_service.create_embeddings", return_value=["v"]),
        ):
            details = {}
            self.service.search_points(company_id=3, agent_id=5, question="ඩි ලිවරි කොච්චර කල්ද", details=details)
            self.service.search_points(company_id=3, agent_id=5, question="ඩි ලිවරි කොච්චර කල්ද")

        self.assertEqual(details, {"english_query": "How long does delivery take?"})
        sent = translate.call_args.kwargs["input_messages"][0]["content"]
        self.assertIn("Documents in the knowledge base: Guide.pdf\n", sent)
        self.assertIn("Frequent knowledge base terms: delivery,", sent)
        self.assertNotIn(" the,", sent)
        self.assertIn("Question: ඩි ලිවරි කොච්චර කල්ද", sent)
        self.assertEqual(self.service.client.scroll.call_count, 1)  # cached

    def test_translation_can_be_disabled(self):
        with patch.dict(os.environ, {"KB_TRANSLATE_QUERIES": "false"}), patch(
            "retrieval_service.openai_service.call_text"
        ) as translate:
            self.assertIsNone(RetrievalService.english_search_query("ෆයිබර් පැකේජ", "test-key"))
        translate.assert_not_called()


if __name__ == "__main__":
    unittest.main()
