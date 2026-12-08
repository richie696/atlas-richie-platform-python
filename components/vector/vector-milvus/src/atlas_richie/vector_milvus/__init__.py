"""Milvus v2 REST adapter with application IDs and pre-recall ACL predicates."""

import json
import re

import httpx

from atlas_richie.vector_core import (
    VectorScoreSemantics, VectorScoreThresholdExecution, VectorScoreThresholdKind, VectorStoreId, diversify,
)
from atlas_richie.vector_core.engine import VectorStoreError
from atlas_richie.vector_core.filters import And, Not, Or
from atlas_richie.vector_core.payload import (
    checked_vector, metadata_tokens, predicate_tokens, require_cosine_options,
    text_hit, text_payload, token_filter_capabilities,
)


def _predicate(node):
    match node:
        case And(filters=children):
            return "(" + " and ".join(map(_predicate, children)) + ")"
        case Or(filters=children):
            return "(" + " or ".join(map(_predicate, children)) + ")"
        case Not(filter=child):
            return "not (" + _predicate(child) + ")"
        case _:
            return "json_contains_any(atlas_tags, " + json.dumps(predicate_tokens(node)) + ")"


class MilvusStore:
    def __init__(self, url, collection, dimension, *, token=None, database="default", store_id="milvus"):
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", collection) or dimension < 1:
            raise ValueError("invalid Milvus collection or dimension")
        self.store_id = VectorStoreId(store_id)
        self.collection = collection
        self.dimension = dimension
        self.database = database
        self._client = httpx.Client(base_url=url, headers={"Authorization": "Bearer " + token} if token else {})

    def _post(self, operation, *, timeout=30, **arguments):
        body = {"collectionName": self.collection, "dbName": self.database, **arguments}
        response = self._client.post("/v2/vectordb/" + operation, json=body, timeout=timeout)
        response.raise_for_status()
        result = response.json()
        if result["code"] != 0:
            raise VectorStoreError(f"Milvus {operation} failed with code {result['code']}")
        return result.get("data")

    def ensure_collection(self):
        if not self._post("collections/has")["has"]:
            self._post("collections/create", dimension=self.dimension, metricType="COSINE",
                       idType="VarChar", primaryFieldName="id", vectorFieldName="vector",
                       params={"max_length": "65535", "consistencyLevel": "Strong"})
        info = self._post("collections/describe")
        fields = {f["name"]: f for f in info["fields"]}
        v = fields.get("vector", {})
        params = {p["key"]: p["value"] for p in v.get("params", [])}
        if (int(params.get("dim", 0)) != self.dimension or not fields.get("id", {}).get("primaryKey")
                or fields["id"]["type"] != "VarChar" or not info.get("enableDynamicField")
                or not any(i.get("fieldName") == "vector" and i.get("metricType") == "COSINE"
                           for i in info.get("indexes", []))):
            raise ValueError("existing Milvus collection has an incompatible schema")

    def capabilities(self):
        return token_filter_capabilities("eq,in,contains-any,exists,and,or,not")

    def score_semantics(self):
        return VectorScoreSemantics.final_score(
            "milvus.cosine", 0, 1, True, "(1+cosine)/2", VectorScoreThresholdKind.NORMALIZED_RELEVANCE,
            VectorScoreThresholdExecution.ADAPTER_NORMALIZED)

    def upsert(self, records):
        rows = [{"id": r.id, "vector": checked_vector(r.vector, self.dimension),
                 "atlas_payload": json.dumps(text_payload(r), allow_nan=False),
                 "atlas_tags": metadata_tokens(r.metadata)} for r in records]
        return self._post("entities/upsert", data=rows)["upsertCount"] if rows else 0

    def search(self, query_vector, resolved):
        require_cosine_options(resolved)
        include_vectors = resolved.diversification.requires_candidate_vectors()
        query = {"data": [checked_vector(query_vector, self.dimension)], "annsField": "vector",
                 "limit": resolved.candidate_limit, "consistencyLevel": "Strong",
                 "outputFields": ["atlas_payload", "vector"] if include_vectors else ["atlas_payload"]}
        if resolved.filter:
            query["filter"] = _predicate(resolved.filter)
        hits = []
        for item in self._post("entities/search", timeout=resolved.timeout.total_seconds(), **query):
            score = (1 + item["distance"]) / 2
            if score >= resolved.min_score:
                hits.append(text_hit(json.loads(item["atlas_payload"]), score, item.get("vector")))
        return diversify(hits, resolved.top_k, resolved.diversification)

    def delete(self, ids):
        if not ids:
            return 0
        # Milvus reports tombstone count even for absent primary keys.
        found = self._post("entities/get", id=list(dict.fromkeys(ids)), outputFields=["id"], consistencyLevel="Strong")
        if found:
            self._post("entities/delete", filter="id in " + json.dumps([r["id"] for r in found]))
        return len(found)

    def close(self):
        self._client.close()
