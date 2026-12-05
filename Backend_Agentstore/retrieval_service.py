from __future__ import annotations

import contextvars
import os
import re
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from dotenv import load_dotenv
from qdrant_client import QdrantClient
from qdrant_client.http import models as qdrant_models
from qdrant_client.http.exceptions import UnexpectedResponse

from agent_configuration_service import company_kb_collection_id
from openai_service import openai_service

load_dotenv()


class RetrievalService:
    def __init__(self):
        self.qdrant_url = os.getenv("QDRANT_URL", "http://localhost:6333")
        self.qdrant_api_key = os.getenv("QDRANT_API_KEY") or None
        self.embedding_model = os.getenv("OPENAI_EMBEDDING_MODEL", "text-embedding-3-small").strip() or "text-embedding-3-small"
        self.vector_size = int(os.getenv("OPENAI_EMBEDDING_DIMENSIONS") or os.getenv("QDRANT_VECTOR_SIZE", "1536"))
        self.min_similarity_score = self._minimum_similarity_score()
        self.client = QdrantClient(url=self.qdrant_url, api_key=self.qdrant_api_key)
        self._hint_cache: dict[tuple[str, int], tuple[float, dict[str, list[str]]]] = {}

    @staticmethod
    def _minimum_similarity_score() -> float:
        """Return the cosine-similarity floor for KB context.

        The score is configurable so it can be tuned for a workspace's
        content. A malformed value falls back to the safe default.
        """
        try:
            score = float(os.getenv("KB_MIN_SIMILARITY_SCORE", "0.60"))
        except (TypeError, ValueError):
            return 0.60
        return min(1.0, max(-1.0, score))

    def _filter_by_similarity(self, points, min_score: float | None = None):
        floor = self.min_similarity_score if min_score is None else min_score
        filtered = []
        for point in points:
            try:
                score = float(getattr(point, "score", None))
            except (TypeError, ValueError):
                continue
            if score >= floor:
                filtered.append(point)
        return filtered

    @property
    def skip_translation_score(self) -> float:
        """Best score at which the English-translated search is not waited for."""
        try:
            return float(os.getenv("KB_SKIP_TRANSLATION_SCORE", "0.75"))
        except (TypeError, ValueError):
            return 0.75

    def collection_name(self, company_id: int) -> str:
        return company_kb_collection_id(company_id)

    # Speech recognition writes the English words Sri Lankans mix into Sinhala phonetically, often in
    # broken pieces that look like unrelated Sinhala words. A literal translation of those found nothing.
    # Nothing here is specific to one knowledge base: the model reads odd words by sound and matches them
    # against the agent's own document titles and most frequent English terms (document_hints).
    TRANSLATION_INSTRUCTIONS = (
        "You turn a spoken Sinhala/Tamil/Singlish question into a short English search query for a "
        "knowledge base. The text comes from speech recognition and is often garbled.\n"
        "- Sri Lankans mix many English words into Sinhala, and the recognizer writes them by sound in "
        # No example words here: the model copied them into unrelated questions ("delivery").
        "Sinhala letters. One English word is often split by spaces into pieces, and a piece can look like "
        "a real Sinhala word with an unrelated meaning.\n"
        "- How Sinhala letters spell English sounds: ප්‍ර / ප් ර = pr, ග්‍ර / ග් ර = gr, ජ = j, ක්ස් = x or "
        "-cts/-cks, ඩ or ද = d, ට = t, ෆ = f, ඇ = a as in 'app', ඕ = o as in 'order', ්  (hal) = no vowel.\n"
        "- If a literal Sinhala reading of a word makes no sense in the question, say the pieces aloud, join "
        "them, and pick the English word they sound like. Strongly prefer words from the knowledge base terms "
        "given below, or common words for that kind of document.\n"
        "- Keep what is being asked: write the full question in English, not a summary or a list of keywords.\n"
        "- Keep names, numbers and units unchanged. Output only the English question, nothing else."
    )
    _HINT_CACHE_SECONDS = 300
    _HINT_STOPWORDS = frozenset(
        "the and for with that this from your have will are was were been into about their they them then than "
        "which what when where who how why can could would should may might must also more most such other some "
        "only over under after before between using used use based through each both all any its our out not but "
        "you yours his her has had did does doing done very here there these those just like get got now".split()
    )

    def document_hints(self, collection: str, agent_id: int, max_titles: int = 15, max_terms: int = 60) -> dict[str, list[str]]:
        """Titles and most frequent English terms of an agent's documents (cached), as translation hints.

        Built from whatever the agent has ingested, so it adapts to any uploaded document."""
        key = (collection, agent_id)
        cached = self._hint_cache.get(key)
        if cached and time.monotonic() - cached[0] < self._HINT_CACHE_SECONDS:
            return cached[1]
        titles: list[str] = []
        terms: Counter[str] = Counter()
        try:
            points, _next = self.client.scroll(
                collection_name=collection,
                scroll_filter=qdrant_models.Filter(
                    must=[qdrant_models.FieldCondition(key="agent_id", match=qdrant_models.MatchValue(value=agent_id))]
                ),
                limit=256,
                with_payload=["document_title", "text"],
                with_vectors=False,
            )
            for point in points:
                payload = getattr(point, "payload", None) or {}
                title = str(payload.get("document_title") or "").strip()
                if title and title not in titles and len(titles) < max_titles:
                    titles.append(title)
                for word in re.findall(r"[A-Za-z][A-Za-z+#&-]{2,}", str(payload.get("text") or "")):
                    lowered = word.lower()
                    if lowered not in self._HINT_STOPWORDS:
                        terms[lowered] += 1
        except Exception as exc:  # Only a hint; never block the search.
            print(f"WARN KB document hints unavailable: {type(exc).__name__}: {exc}", flush=True)
        hints = {"titles": titles, "terms": [word for word, _count in terms.most_common(max_terms)]}
        self._hint_cache[key] = (time.monotonic(), hints)
        return hints

    @classmethod
    def english_search_query(
        cls, question: str, api_key: str, document_hints: dict[str, list[str]] | None = None
    ) -> str | None:
        """English version of a Sinhala/Tamil question for searching English content.

        Matching a Sinhala question against English chunks scored lower than English to
        English, so relevant chunks could fall under KB_MIN_SIMILARITY_SCORE. Returns None
        when no translation is needed, it is disabled (KB_TRANSLATE_QUERIES=false) or fails.
        """
        if os.getenv("KB_TRANSLATE_QUERIES", "true").strip().lower() in {"0", "false", "no"}:
            return None
        if not any("඀" <= char <= "෿" or "஀" <= char <= "௿" for char in question):
            return None
        hints = document_hints or {}
        context = []
        if hints.get("titles"):
            context.append(f"Documents in the knowledge base: {', '.join(hints['titles'])}")
        if hints.get("terms"):
            context.append(f"Frequent knowledge base terms: {', '.join(hints['terms'])}")
        message = "\n".join(context + ["", f"Question: {question}"]) if context else question
        try:
            translated = openai_service.call_text(
                api_key=api_key,
                model=os.getenv("KB_QUERY_TRANSLATION_MODEL", "").strip() or "gpt-4o-mini",
                instructions=cls.TRANSLATION_INSTRUCTIONS,
                input_messages=[{"role": "user", "content": message}],
                max_output_tokens=120,
            )
        except Exception as exc:  # Translation only improves search; never block it.
            print(f"WARN KB query translation failed: {type(exc).__name__}: {exc}", flush=True)
            return None
        translated = (translated or "").strip().strip('"').strip()
        if not translated or translated == question:
            return None
        print(f"INFO KB search also uses English query: {translated[:200]}", flush=True)
        return translated

    def search_points(
        self,
        *,
        company_id: int,
        agent_id: int,
        question: str,
        top_k: int = 5,
        min_score: float | None = None,
        details: dict[str, Any] | None = None,
    ):
        """Search the agent's KB. When `details` is given, details["english_query"] is set to the
        English rewrite of a Sinhala/Tamil question if one was used, so the answer step can see
        what a garbled spoken question most likely meant."""
        collection = self.collection_name(company_id)
        api_key = os.getenv("OPENAI_API_KEY")
        if not api_key:
            raise RuntimeError("OPENAI_API_KEY is required for knowledge-base retrieval.")

        def embed(texts: list[str]):
            return openai_service.create_embeddings(
                api_key=api_key,
                model=self.embedding_model,
                inputs=texts,
                dimensions=self.vector_size,
            )

        def translated_vector():
            english_query = self.english_search_query(
                question, api_key, self.document_hints(collection, agent_id)
            )
            return (english_query, embed([english_query])[0]) if english_query else None

        def score_of(point) -> float:
            score = getattr(point, "score", None)
            return float(score) if isinstance(score, (int, float)) else float("-inf")

        def search(vector):
            return self._search_vector(collection, vector, agent_id, top_k)

        # The English version of a Sinhala question is translated and embedded in a second thread
        # while the question itself is searched. When the question alone already matches well
        # (Sinhala documents, or a clear Sinhala question) the translation is not waited for,
        # which saves about a second on every Sinhala turn.
        pool = ThreadPoolExecutor(max_workers=1)
        try:
            # The worker runs in a copy of this context so token usage is still recorded.
            translated = pool.submit(contextvars.copy_context().run, translated_vector)
            best_by_id = {}

            def collect(points) -> None:
                # A chunk found by both queries keeps its best score.
                for point in points:
                    key = getattr(point, "id", None)
                    key = id(point) if key is None else key
                    previous = best_by_id.get(key)
                    if previous is None or score_of(point) > score_of(previous):
                        best_by_id[key] = point

            collect(search(embed([question])[0]))
            if best_by_id and max(score_of(p) for p in best_by_id.values()) >= self.skip_translation_score:
                extra = None
            else:
                try:
                    extra = translated.result()
                except Exception as exc:  # Translation only improves search; never block it.
                    print(f"WARN KB translated search failed: {type(exc).__name__}: {exc}", flush=True)
                    extra = None
            if extra is not None:
                english_query, english_vector = extra
                if details is not None:
                    details["english_query"] = english_query
                collect(search(english_vector))
        finally:
            pool.shutdown(wait=False)
        ranked = sorted(best_by_id.values(), key=score_of, reverse=True)
        kept = self._filter_by_similarity(ranked[:top_k], min_score)
        floor = self.min_similarity_score if min_score is None else min_score
        print(
            f"INFO KB search agent={agent_id}: {len(ranked)} candidate(s), "
            f"top scores={[round(score_of(p), 3) for p in ranked[:5]]}, floor={floor}, kept={len(kept)}",
            flush=True,
        )
        return kept

    def _search_vector(self, collection: str, query_vector, agent_id: int, top_k: int):
        query_filter = qdrant_models.Filter(
            must=[
                qdrant_models.FieldCondition(
                    key="agent_id",
                    match=qdrant_models.MatchValue(value=agent_id),
                ),
                qdrant_models.FieldCondition(
                    key="embedding_model",
                    match=qdrant_models.MatchValue(value=self.embedding_model),
                ),
                qdrant_models.FieldCondition(
                    key="embedding_dimensions",
                    match=qdrant_models.MatchValue(value=self.vector_size),
                ),
            ]
        )
        search_error: Exception | None = None
        try:
            points = self.client.search(
                collection_name=collection,
                query_vector=query_vector,
                query_filter=query_filter,
                limit=top_k,
                with_payload=True,
                with_vectors=False,
            )
            return list(points)
        except UnexpectedResponse as exc:
            search_error = exc
            if exc.status_code not in {404, 405, 410}:
                raise

        try:
            response = self.client.query_points(
                collection_name=collection,
                query=query_vector,
                query_filter=query_filter,
                limit=top_k,
                with_payload=True,
                with_vectors=False,
            )
        except UnexpectedResponse as exc:
            if exc.status_code == 404:
                return []
            raise search_error or exc from exc
        return list(response.points)

    def search(self, *, company_id: int, agent_id: int, question: str, top_k: int = 5) -> dict[str, Any]:
        result = self.search_points(
            company_id=company_id,
            agent_id=agent_id,
            question=question,
            top_k=top_k,
        )
        return {
            "answer": "\n\n".join((point.payload or {}).get("text", "") for point in result),
            "sources": [point.payload for point in result],
        }


retrieval_service = RetrievalService()
