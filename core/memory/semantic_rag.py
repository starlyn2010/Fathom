"""Lightweight TF-IDF semantic memory (no external database)."""

from __future__ import annotations

import json
import os
from typing import List, Tuple

from core.memory.semantic_rag_stopwords import STOPWORDS as SEMANTIC_STOPWORDS


class SemanticMemory:
    def __init__(self, storage_path: str, max_documents: int = 1500):
        self.storage_path = storage_path
        self.max_documents = max_documents
        self.vectorizer = None
        self.documents: List[str] = []
        self.vectors = None
        self._index_built = False
        self.load()

    def load(self) -> None:
        if not os.path.exists(self.storage_path):
            return
        try:
            with open(self.storage_path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
            memories = data.get("memories", {})
            self.documents = [
                str(item.get("content", ""))
                for item in memories.values()
                if isinstance(item, dict) and item.get("content")
            ][-self.max_documents :]
        except Exception:
            self.documents = []
        self.vectors = None
        self._index_built = False

    def _ensure_index(self) -> None:
        if self._index_built:
            return
        if not self.documents:
            self.vectors = None
            self._index_built = True
            return
        try:
            from sklearn.feature_extraction.text import TfidfVectorizer

            if self.vectorizer is None:
                self.vectorizer = TfidfVectorizer(
                    stop_words=list(SEMANTIC_STOPWORDS),
                    lowercase=True,
                    ngram_range=(1, 2),
                    sublinear_tf=True,
                    min_df=1,
                )
            self.vectors = self.vectorizer.fit_transform(self.documents)
        except Exception:
            self.vectors = None
        self._index_built = True

    def find_relevant(self, query: str, top_k: int = 3) -> List[Tuple[str, float]]:
        if not self.documents:
            return []
        self._ensure_index()
        if self.vectors is None or self.vectorizer is None:
            return []
        try:
            from sklearn.metrics.pairwise import cosine_similarity

            query_vec = self.vectorizer.transform([query])
            similarities = cosine_similarity(query_vec, self.vectors).flatten()
        except Exception:
            return []

        ranked = similarities.argsort()[-top_k:][::-1]
        results: List[Tuple[str, float]] = []
        for index in ranked:
            score = float(similarities[index])
            if score >= 0.25:
                results.append((self.documents[int(index)], score))
        return results

    def add_document(self, content: str) -> None:
        if not content:
            return
        self.documents.append(content)
        if len(self.documents) > self.max_documents:
            self.documents = self.documents[-self.max_documents :]
        self._index_built = False
