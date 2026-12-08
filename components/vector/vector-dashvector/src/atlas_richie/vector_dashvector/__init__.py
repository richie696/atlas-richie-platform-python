"""Dense cosine search against an adapter-owned DashVector collection."""

from hashlib import sha256
from itertools import batched
import json
import re

import httpx

from atlas_richie.vector_core import (
    VectorScoreSemantics, VectorScoreThresholdExecution, VectorScoreThresholdKind, VectorStoreId, diversify,
)
from atlas_richie.vector_core.engine import VectorCapabilityMismatchError, VectorStoreError
from atlas_richie.vector_core.filters import And, Not, Or
from atlas_richie.vector_core.payload import (
    checked_vector, metadata_tokens, predicate_tokens, require_cosine_options, text_hit,
    text_payload, token_filter_capabilities,
)


# DashVector accepts scalar fields. Populate every slot on replacement so a
# revoked membership cannot survive an upsert that merges individual fields.
_SLOTS = tuple(f"atlas_acl_{index}" for index in range(16))


def _document_id(application_id):
    return sha256(application_id.encode("utf-8")).hexdigest()


def _fields(record):
    tokens = list(dict.fromkeys(metadata_tokens(record.metadata)))
    if len(tokens) > len(_SLOTS):
        raise VectorCapabilityMismatchError("DashVector record exceeds 16 indexed metadata tokens")
    padded = tokens + ["-"] * (len(_SLOTS) - len(tokens))
    return {**dict(zip(_SLOTS, padded, strict=True)), "atlas_payload": json.dumps(text_payload(record), allow_nan=False)}


def _predicate(node, negated=False):
    match node:
        case Not(filter=child):
            return _predicate(child, not negated)
        case And(filters=children) | Or(filters=children):
            joiner = " and " if isinstance(node, And) != negated else " or "
            return "(" + joiner.join(_predicate(child, negated) for child in children) + ")"
        case _:
            operator, joiner = ("!=", " and ") if negated else ("=", " or ")
            tokens = predicate_tokens(node)
            terms = (f"{slot} {operator} '{token}'" for token in tokens for slot in _SLOTS)
            return "(" + joiner.join(terms) + ")"


class DashVectorStore:
    def __init__(self, url, collection, dimension, *, api_key, store_id="dashvector", transport=None):
        if not re.fullmatch(r"[A-Za-z0-9_-]{3,32}", collection) or not 1 < dimension <= 20_000:
            raise ValueError("invalid DashVector collection or dimension")
        self.store_id = VectorStoreId(store_id)
        self.dimension = dimension
        self._path = f"/v1/collections/{collection}/"
        self._client = httpx.Client(base_url=url, headers={"dashvector-auth-token": api_key}, transport=transport)

    def _request(self, method, operation, **options):
        response = self._client.request(method, self._path + operation, **options)
        response.raise_for_status()
        result = response.json()
        if result["code"] != 0:
            raise VectorStoreError(f"DashVector {operation} failed with code {result['code']}")
        return result.get("output")

    def capabilities(self):
        return token_filter_capabilities("eq,in,contains-any,exists,and,or,not")

    def score_semantics(self):
        return VectorScoreSemantics.final_score(
            "dashvector.cosine", 0, 1, True, "1-distance/2", VectorScoreThresholdKind.NORMALIZED_RELEVANCE,
            VectorScoreThresholdExecution.ADAPTER_NORMALIZED,
        )

    def upsert(self, records):
        docs = [{"id": _document_id(r.id), "vector": checked_vector(r.vector, self.dimension),
                 "fields": _fields(r)} for r in records]
        for batch in batched(docs, 128):
            self._request("POST", "docs/upsert", json={"docs": batch})
        return len(docs)

    def search(self, query_vector, resolved):
        require_cosine_options(resolved)
        if resolved.candidate_limit > 1024:
            raise VectorCapabilityMismatchError("DashVector topk cannot exceed 1024")
        query = {"vector": checked_vector(query_vector, self.dimension), "topk": resolved.candidate_limit,
                 "include_vector": resolved.diversification.requires_candidate_vectors(),
                 "output_fields": ["atlas_payload"]}
        if resolved.filter is not None:
            query["filter"] = _predicate(resolved.filter)
        rows = self._request("POST", "query", json=query, timeout=resolved.timeout.total_seconds())
        hits = []
        for row in rows:
            score = 1 - row["score"] / 2
            if score >= resolved.min_score:
                hits.append(text_hit(json.loads(row["fields"]["atlas_payload"]), score, row.get("vector")))
        return diversify(hits, resolved.top_k, resolved.diversification)

    def delete(self, ids):
        count = 0
        for batch in batched(dict.fromkeys(map(_document_id, ids)), 64):
            found = self._request("GET", "docs", params={"ids": ",".join(batch)})
            count += sum(bool(found.get(key)) for key in batch)
            # A newly written document may be invisible to GET. Delete every
            # requested key even when the observation used for the count lags.
            self._request("DELETE", "docs", json={"ids": batch})
        return count

    def close(self):
        self._client.close()
