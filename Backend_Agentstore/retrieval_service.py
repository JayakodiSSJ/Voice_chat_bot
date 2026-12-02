from __future__ import annotations

import os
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

    def _filter_by_similarity(self, points):
        filtered = []
        for point in points:
            try:
                score = float(getattr(point, "score", None))
            except (TypeError, ValueError):
                continue
            if score >= self.min_similarity_score:
                filtered.append(point)
        return filtered

    def collection_name(self, company_id: int) -> str:
        return company_kb_collection_id(company_id)

    @staticmethod
    def english_search_query(question: str, api_key: str) -> str | None:
        """English version of a Sinhala/Tamil question for searching English content.

        Matching a Sinhala question against English chunks scored lower than English to
        English, so relevant chunks could fall under KB_MIN_SIMILARITY_SCORE. Returns None
        when no translation is needed, it is disabled (KB_TRANSLATE_QUERIES=false) or fails.
        """
        if os.getenv("KB_TRANSLATE_QUERIES", "true").strip().lower() in {"0", "false", "no"}:
            return None
        if not any("඀" <= char <= "෿" or "஀" <= char <= "௿" for char in question):
            return None
        try:
            translated = openai_service.call_text(
                api_key=api_key,
                model=os.getenv("KB_QUERY_TRANSLATION_MODEL", "").strip() or "gpt-4o-mini",
                instructions=(
                    "Translate the user's question into English so it can be used to search an English "
                    "knowledge base about telecom products and services (SLT-MOBITEL). The question may be "
                    "Sinhala, Tamil, Singlish or mixed. Keep product names, numbers and units unchanged. "
                    "Output only the English question, nothing else."
                ),
                input_messages=[{"role": "user", "content": question}],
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

    def search_points(self, *, company_id: int, agent_id: int, question: str, top_k: int = 5):
        collection = self.collection_name(company_id)
        api_key = os.getenv("OPENAI_API_KEY")
        if not api_key:
            raise RuntimeError("OPENAI_API_KEY is required for knowledge-base retrieval.")
        queries = [question]
        english_query = self.english_search_query(question, api_key)
        if english_query:
            queries.append(english_query)
        query_vectors = openai_service.create_embeddings(
            api_key=api_key,
            model=self.embedding_model,
            inputs=queries,
            dimensions=self.vector_size,
        )
        def score_of(point) -> float:
            score = getattr(point, "score", None)
            return float(score) if isinstance(score, (int, float)) else float("-inf")

        # A chunk found by both queries keeps its best score.
        best_by_id = {}
        for query_vector in query_vectors:
            for point in self._search_vector(collection, query_vector, agent_id, top_k):
                key = getattr(point, "id", None)
                key = id(point) if key is None else key
                previous = best_by_id.get(key)
                if previous is None or score_of(point) > score_of(previous):
                    best_by_id[key] = point
        ranked = sorted(best_by_id.values(), key=score_of, reverse=True)
        return self._filter_by_similarity(ranked[:top_k])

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
