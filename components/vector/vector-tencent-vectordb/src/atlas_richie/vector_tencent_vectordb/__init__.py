"""Tencent Cloud VectorDB document API with native array filters."""

import json
from itertools import batched

import httpx

from atlas_richie.vector_core import (
    VectorScoreSemantics, VectorScoreThresholdExecution, VectorScoreThresholdKind, VectorStoreId, diversify,
)
from atlas_richie.vector_core.engine import VectorStoreError
from atlas_richie.vector_core.filters import And, Not, Or
from atlas_richie.vector_core.payload import (
    checked_vector, metadata_tokens, predicate_tokens, require_cosine_options, text_hit,
    text_payload, token_filter_capabilities,
)


def _predicate(node):
    match node:
        case And(filters=children) | Or(filters=children):
            joiner = " and " if isinstance(node, And) else " or "
            return "(" + joiner.join(_predicate(child) for child in children) + ")"
        case Not(filter=child):
            return "(not (" + _predicate(child) + "))"
        case _:
            return "atlas_tags include (" + ", ".join(map(json.dumps, predicate_tokens(node))) + ")"


class TencentVectorDBStore:
    def __init__(self, url, database, collection, dimension, *, account, api_key,
                 store_id="tencent-vectordb", transport=None):
        if not database or not collection or dimension < 1:
            raise ValueError("expected database, collection and positive dimension")
        self.store_id = VectorStoreId(store_id)
        self.dimension = dimension
        self._scope = {"database": database, "collection": collection}
        auth = f"Bearer account={account}&api_key={api_key}"
        self._client = httpx.Client(base_url=url, headers={"Authorization": auth}, transport=transport)

    def _post(self, operation, payload, *, timeout=30):
        response = self._client.post("/document/" + operation, json={**self._scope, **payload}, timeout=timeout)
        response.raise_for_status()
        result = response.json()
        if result["code"] != 0:
            raise VectorStoreError(f"Tencent VectorDB {operation} failed with code {result['code']}")
        return result

    def capabilities(self):
        return token_filter_capabilities("eq,in,contains-any,exists,and,or,not")

    def score_semantics(self):
        return VectorScoreSemantics.final_score(
            "tencent-vectordb.cosine", 0, 1, True, "(1+cosine)/2", VectorScoreThresholdKind.NORMALIZED_RELEVANCE,
            VectorScoreThresholdExecution.ADAPTER_NORMALIZED,
        )

    def upsert(self, records):
        docs = [{"id": r.id, "vector": checked_vector(r.vector, self.dimension),
                 "atlas_payload": json.dumps(text_payload(r), allow_nan=False),
                 "atlas_tags": metadata_tokens(r.metadata) or ["-"]} for r in records]
        return sum(self._post("upsert", {"documents": batch})["affectedCount"] for batch in batched(docs, 100))

    def search(self, query_vector, resolved):
        require_cosine_options(resolved)
        query = {"vectors": [checked_vector(query_vector, self.dimension)], "limit": resolved.candidate_limit,
                 "retrieveVector": resolved.diversification.requires_candidate_vectors(),
                 "outputFields": ["atlas_payload"]}
        if resolved.filter is not None:
            query["filter"] = _predicate(resolved.filter)
        rows, = self._post("search", {"search": query}, timeout=resolved.timeout.total_seconds())["documents"]
        hits = []
        for row in rows:
            score = (1 + row["score"]) / 2
            if score >= resolved.min_score:
                hits.append(text_hit(json.loads(row["atlas_payload"]), score, row.get("vector")))
        return diversify(hits, resolved.top_k, resolved.diversification)

    def delete(self, ids):
        return sum(self._post("delete", {"query": {"documentIds": batch}})["affectedCount"]
                   for batch in batched(dict.fromkeys(ids), 1000))

    def close(self):
        self._client.close()
