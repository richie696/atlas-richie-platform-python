"""VikingDB v2 data-plane adapter with scalar-index ACL predicates."""

from itertools import batched
import json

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


def _predicate(node, negated=False):
    match node:
        case Not(filter=child):
            return _predicate(child, not negated)
        case And(filters=children) | Or(filters=children):
            operator = "and" if isinstance(node, And) != negated else "or"
            return {"op": operator, "conds": [_predicate(child, negated) for child in children]}
        case _:
            return {"op": "must_not" if negated else "must", "field": "atlas_tags", "conds": predicate_tokens(node)}


class VikingDBStore:
    def __init__(self, url, collection, index, dimension, *, api_key, store_id="vikingdb", transport=None):
        if not collection or not index or dimension < 1:
            raise ValueError("expected collection, index and positive dimension")
        self.store_id = VectorStoreId(store_id)
        self.dimension = dimension
        self.collection = collection
        self.index = index
        self._client = httpx.Client(base_url=url, headers={"Authorization": f"Bearer {api_key}"}, transport=transport)

    def _post(self, operation, payload, *, timeout=30):
        response = self._client.post("/api/vikingdb/data/" + operation,
                                     json={"collection_name": self.collection, **payload}, timeout=timeout)
        response.raise_for_status()
        result = response.json()
        if result["code"] != "Success":
            raise VectorStoreError(f"VikingDB {operation} failed with code {result['code']}")
        return result.get("result")

    def capabilities(self):
        return token_filter_capabilities("eq,in,contains-any,exists,and,or,not")

    def score_semantics(self):
        return VectorScoreSemantics.final_score(
            "vikingdb.cosine", 0, 1, True, "(1+cosine)/2", VectorScoreThresholdKind.NORMALIZED_RELEVANCE,
            VectorScoreThresholdExecution.ADAPTER_NORMALIZED,
        )

    def upsert(self, records):
        rows = []
        for record in records:
            vector = checked_vector(record.vector, self.dimension)
            rows.append({"id": record.id, "vector": vector,
                         "atlas_tags": metadata_tokens(record.metadata) or ["-"],
                         "atlas_payload": json.dumps(text_payload(record), allow_nan=False),
                         "atlas_vector": json.dumps(vector, separators=(",", ":"))})
        for batch in batched(rows, 100):
            self._post("upsert", {"data": batch})
        return len(rows)

    def search(self, query_vector, resolved):
        require_cosine_options(resolved)
        include = resolved.diversification.requires_candidate_vectors()
        query = {"index_name": self.index, "dense_vector": checked_vector(query_vector, self.dimension),
                 "limit": resolved.candidate_limit, "output_fields": ["atlas_payload", "atlas_vector"]
                 if include else ["atlas_payload"]}
        if resolved.filter is not None:
            query["filter"] = _predicate(resolved.filter)
        result = self._post("search/vector", query, timeout=resolved.timeout.total_seconds())
        hits = []
        for row in result["data"]:
            score = (1 + row["score"]) / 2
            if score >= resolved.min_score:
                fields = row["fields"]
                vector = json.loads(fields["atlas_vector"]) if include else None
                hits.append(text_hit(json.loads(fields["atlas_payload"]), score, vector))
        return diversify(hits, resolved.top_k, resolved.diversification)

    def delete(self, ids):
        count = 0
        for batch in batched(dict.fromkeys(ids), 100):
            found = self._post("fetch_in_collection", {"ids": batch})
            count += len(found["fetch"])
            self._post("delete", {"ids": batch})
        return count

    def close(self):
        self._client.close()
