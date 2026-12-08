"""Qdrant dense cosine search over an explicitly configured collection."""

import re
from uuid import NAMESPACE_URL, uuid5

import httpx

from atlas_richie.vector_core import (
    VectorCapability, VectorCapabilityDescriptor, VectorScoreSemantics,
    VectorScoreThresholdExecution, VectorScoreThresholdKind,
    VectorStoreCapabilities, VectorStoreId, diversify,
)
from atlas_richie.vector_core.engine import (
    VectorProviderUnavailableError, VectorStoreAccessDeniedError,
    VectorStoreError, VectorStoreNotExistsError,
)
from atlas_richie.vector_core.payload import checked_vector, require_cosine_options, text_hit, text_payload
from .filter import compile_filter, indexed_fields


class QdrantStore:
    def __init__(self, endpoint: str, collection: str, dimension: int, *, api_key: str | None = None,
                 store_id: str = "qdrant"):
        if not re.fullmatch(r"[A-Za-z0-9_-]+", collection) or dimension < 1:
            raise ValueError("invalid collection or vector dimension")
        self.store_id = VectorStoreId(store_id)
        self.collection = collection
        self.dimension = dimension
        self._path = "/collections/" + collection
        self._client = httpx.Client(base_url=endpoint, headers={"api-key": api_key} if api_key else {})

    def _request(self, method, suffix="", **kwargs):
        try:
            response = self._client.request(method, self._path + suffix, **kwargs)
            response.raise_for_status()
        except httpx.TransportError as exc:
            raise VectorProviderUnavailableError("Qdrant connection failed") from exc
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            error = {401: VectorStoreAccessDeniedError, 403: VectorStoreAccessDeniedError,
                     404: VectorStoreNotExistsError}.get(status, VectorStoreError)
            raise error(f"Qdrant returned HTTP {status}") from exc
        return response.json()["result"]

    def ensure_collection(self):
        try:
            info = self._request("GET")
        except VectorStoreNotExistsError:
            try:
                self._request("PUT", json={"vectors": {"size": self.dimension, "distance": "Cosine"}})
            except VectorStoreError as exc:
                if not isinstance(exc.__cause__, httpx.HTTPStatusError) or exc.__cause__.response.status_code != 409:
                    raise
            info = self._request("GET")
        vectors = info["config"]["params"]["vectors"]
        if vectors.get("size") != self.dimension or vectors.get("distance") != "Cosine":
            raise ValueError("collection must use an unnamed cosine vector of the configured dimension")

    def capabilities(self):
        return VectorStoreCapabilities([VectorCapabilityDescriptor.supported(capability) for capability in (
            VectorCapability.NATIVE_FILTER, VectorCapability.ACL_FILTER, VectorCapability.CANDIDATE_VECTOR,
            VectorCapability.PRECOMPUTED_VECTOR, VectorCapability.SCORE_STAGES,
        )])

    def score_semantics(self):
        return VectorScoreSemantics.final_score(
            "qdrant.cosine", 0, 1, True, "(1+cosine)/2", VectorScoreThresholdKind.NORMALIZED_RELEVANCE,
            VectorScoreThresholdExecution.PROVIDER_PUSHED,
        )

    def upsert(self, records):
        points = []
        for record in records:
            payload = text_payload(record)
            points.append({"id": str(uuid5(NAMESPACE_URL, record.id)), "vector": checked_vector(record.vector, self.dimension),
                           "payload": {**payload, "fields": indexed_fields(record.metadata)}})
        if points:
            self._request("PUT", "/points", params={"wait": "true"}, json={"points": points})
        return len(points)

    def search(self, query_vector, resolved):
        require_cosine_options(resolved)
        include_vector = resolved.diversification.requires_candidate_vectors()
        body = {"query": checked_vector(query_vector, self.dimension), "limit": resolved.candidate_limit,
                "score_threshold": resolved.min_score * 2 - 1, "with_vector": include_vector,
                "with_payload": {"exclude": ["fields"]}}
        if resolved.filter is not None:
            body["filter"] = {"must": [compile_filter(resolved.filter)]}
        points = self._request("POST", "/points/query", json=body, timeout=resolved.timeout.total_seconds())["points"]
        hits = []
        for point in points:
            payload = point["payload"]
            hits.append(text_hit(payload, (1 + point["score"]) / 2, point.get("vector") if include_vector else None))
        return diversify(hits, resolved.top_k, resolved.diversification)

    def delete(self, ids):
        points = list({str(uuid5(NAMESPACE_URL, key)) for key in ids})
        if not points:
            return 0
        existing = self._request("POST", "/points", json={"ids": points, "with_payload": False, "with_vector": False})
        if existing:
            self._request("POST", "/points/delete", params={"wait": "true"},
                          json={"points": [point["id"] for point in existing]})
        return len(existing)

    def close(self):
        self._client.close()
