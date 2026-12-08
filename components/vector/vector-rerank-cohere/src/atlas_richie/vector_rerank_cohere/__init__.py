"""Cohere v2 implementation of the vector-core Reranker protocol."""

from __future__ import annotations

from typing import Self

import httpx
from atlas_richie.vector_core import (
    VectorProviderUnavailableError,
    VectorSearchResult,
    VectorStoreError,
)


class CohereReranker:
    """Rerank candidate text while preserving the original retrieval scores and metadata."""

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        endpoint: str = "https://api.cohere.com/v2/rerank",
        timeout: float = 10.0,
    ) -> None:
        if not api_key.strip() or not model.strip():
            raise ValueError("Cohere API key and model are required")
        self._client = httpx.Client(timeout=timeout, trust_env=False)
        self._api_key = api_key
        self._model = model
        self._endpoint = endpoint

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def rerank(
        self, query: str, candidates: list[VectorSearchResult]
    ) -> list[VectorSearchResult]:
        documents: list[str] = []
        rankable: list[VectorSearchResult] = []
        without_text: list[VectorSearchResult] = []
        for candidate in candidates:
            if candidate.content and candidate.content.strip():
                documents.append(candidate.content)
                rankable.append(candidate)
            else:
                without_text.append(candidate)
        if not documents:
            return list(candidates)
        try:
            response = self._client.post(
                self._endpoint,
                headers={"Authorization": f"Bearer {self._api_key}"},
                json={
                    "model": self._model,
                    "query": query,
                    "documents": documents,
                    "top_n": len(documents),
                },
                follow_redirects=False,
            )
        except httpx.RequestError:
            raise VectorProviderUnavailableError(
                "Cohere rerank request failed"
            ) from None
        if response.status_code == 429 or response.status_code >= 500:
            raise VectorProviderUnavailableError(
                f"Cohere rerank is unavailable (HTTP {response.status_code})"
            )
        if not response.is_success:
            raise VectorStoreError(
                f"Cohere rerank rejected the request (HTTP {response.status_code})"
            )
        try:
            order = [item["index"] for item in response.json()["results"]]
        except (ValueError, TypeError, KeyError):
            raise VectorStoreError("Cohere rerank returned an invalid result") from None
        if (
            len(order) != len(rankable)
            or any(
                type(index) is not int or not 0 <= index < len(rankable)
                for index in order
            )
            or len(set(order)) != len(order)
        ):
            raise VectorStoreError("Cohere rerank returned invalid candidate indexes")
        return [rankable[index] for index in order] + without_text


__all__ = ["CohereReranker"]
