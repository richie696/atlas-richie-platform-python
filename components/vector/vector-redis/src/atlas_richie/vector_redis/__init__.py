"""Redis Search dense-vector store. Uses an adapter-owned HASH prefix per index."""

import json
import re
import struct

import redis
from redis.exceptions import ResponseError

from atlas_richie.vector_core import (
    VectorCapability, VectorCapabilityDescriptor, VectorScoreSemantics,
    VectorScoreThresholdExecution, VectorScoreThresholdKind,
    VectorStoreCapabilities, VectorStoreId, diversify,
)
from atlas_richie.vector_core.payload import checked_vector, metadata_tokens, require_cosine_options, text_hit, text_payload
from .filter import compile_filter


class RedisVectorStore:
    def __init__(self, url, index, dimension, *, store_id="redis"):
        if not re.fullmatch(r"[A-Za-z0-9_-]+", index) or dimension < 1:
            raise ValueError("invalid Redis index name or dimension")
        self.index = index
        self.dimension = dimension
        self.store_id = VectorStoreId(store_id)
        self._prefix = f"atlas:vector:{index}:"
        self._client = redis.Redis.from_url(url, decode_responses=False, protocol=2)

    def ensure_index(self):
        try:
            self._client.execute_command("FT.CREATE", self.index, "ON", "HASH", "PREFIX", 1, self._prefix,
                                         "SCHEMA", "tags", "TAG", "embedding", "VECTOR", "FLAT", 6,
                                         "TYPE", "FLOAT32", "DIM", self.dimension, "DISTANCE_METRIC", "COSINE")
        except ResponseError as exc:
            if "index already exists" not in str(exc).lower():
                raise
        raw = self._client.execute_command("FT.INFO", self.index)
        info = dict(zip(raw[::2], raw[1::2]))
        definition = info[b"index_definition"]
        definition = dict(zip(definition[::2], definition[1::2]))
        fields = {row[1]: dict(zip(row[::2], row[1::2])) for row in info[b"attributes"]}
        vector = fields.get(b"embedding", {})
        if (definition.get(b"prefixes") != [self._prefix.encode()] or vector.get(b"dim") != self.dimension
                or vector.get(b"distance_metric") != b"COSINE" or vector.get(b"data_type") != b"FLOAT32"
                or fields.get(b"tags", {}).get(b"type") != b"TAG"):
            raise ValueError("existing Redis Search index has an incompatible schema")

    def capabilities(self):
        descriptors = [VectorCapabilityDescriptor.supported(c) for c in (
            VectorCapability.CANDIDATE_VECTOR, VectorCapability.PRECOMPUTED_VECTOR, VectorCapability.SCORE_STAGES)]
        descriptors.extend(VectorCapabilityDescriptor(c, "1.0", constraints={
            "filter-stage": "provider-recall", "operators": "eq,in,contains-any,exists,and,or,not"
        }) for c in (VectorCapability.ACL_FILTER, VectorCapability.NATIVE_FILTER))
        return VectorStoreCapabilities(descriptors)

    def score_semantics(self):
        return VectorScoreSemantics.final_score(
            "redis.cosine", 0, 1, True, "1-distance/2", VectorScoreThresholdKind.NORMALIZED_RELEVANCE,
            VectorScoreThresholdExecution.ADAPTER_NORMALIZED,
        )

    def _vector(self, values):
        return struct.pack(f"<{self.dimension}f", *checked_vector(values, self.dimension))

    def upsert(self, records):
        with self._client.pipeline(transaction=True) as pipe:
            for record in records:
                pipe.hset(self._prefix + record.id, mapping={
                    "payload": json.dumps(text_payload(record), allow_nan=False), "embedding": self._vector(record.vector),
                    "tags": ",".join(metadata_tokens(record.metadata)),
                })
            return len(pipe.execute())

    def search(self, query_vector, resolved):
        require_cosine_options(resolved)
        where = compile_filter(resolved.filter) if resolved.filter else "*"
        k = resolved.candidate_limit
        fields = ["payload", "distance"]
        if resolved.diversification.requires_candidate_vectors():
            fields.append("embedding")
        raw = self._client.execute_command(
            "FT.SEARCH", self.index, f"({where})=>[KNN {k} @embedding $query AS distance]",
            "PARAMS", 2, "query", self._vector(query_vector), "RETURN", len(fields), *fields,
            "SORTBY", "distance", "ASC", "LIMIT", 0, k, "TIMEOUT", max(1, int(resolved.timeout.total_seconds()*1000)),
            "DIALECT", 2)
        results = []
        for row in raw[2::2]:
            data = dict(zip(row[::2], row[1::2]))
            score = max(0., min(1., 1 - float(data[b"distance"]) / 2))
            if score < resolved.min_score:
                continue
            payload = json.loads(data[b"payload"])
            vector = struct.unpack(f"<{self.dimension}f", data[b"embedding"]) if b"embedding" in data else None
            results.append(text_hit(payload, score, vector))
        return diversify(results, resolved.top_k, resolved.diversification)

    def delete(self, ids):
        keys = [self._prefix + key for key in ids]
        return self._client.delete(*keys) if keys else 0

    def close(self):
        self._client.close()
