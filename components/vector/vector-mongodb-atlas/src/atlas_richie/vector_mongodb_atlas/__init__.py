"""Atlas Vector Search with typed, indexed ACL tokens and cosine similarity."""

import time
from pymongo import ReplaceOne
from pymongo.operations import SearchIndexModel

from atlas_richie.vector_core import (
    VectorScoreSemantics, VectorScoreThresholdExecution, VectorScoreThresholdKind, VectorStoreId, diversify,
)
from atlas_richie.vector_core.engine import VectorStoreError
from atlas_richie.vector_core.filters import And, Not, Or
from atlas_richie.vector_core.payload import (
    checked_vector, metadata_tokens, predicate_tokens, require_cosine_options, text_hit, text_payload,
    token_filter_capabilities,
)


def _filter(node, negated=False):
    match node:
        case Not(filter=child):
            return _filter(child, not negated)
        case And(filters=children) | Or(filters=children):
            op = "$and" if isinstance(node, And) != negated else "$or"
            return {op: [_filter(child, negated) for child in children]}
        case _:
            return {"atlasTags": {"$nin" if negated else "$in": predicate_tokens(node)}}


class AtlasVectorStore:
    def __init__(self, collection, dimension, *, index="atlas_vector", store_id="mongodb-atlas"):
        if not index or dimension < 1:
            raise ValueError("expected index name and positive dimension")
        self.collection = collection
        self.dimension = dimension
        self.index = index
        self.store_id = VectorStoreId(store_id)

    def ensure_index(self, timeout=120):
        specs = [{"type": "vector", "path": "embedding", "numDimensions": self.dimension, "similarity": "cosine"},
                 {"type": "filter", "path": "atlasTags"}]
        if not list(self.collection.list_search_indexes(self.index)):
            self.collection.create_search_index(SearchIndexModel(name=self.index, type="vectorSearch",
                                                                 definition={"fields": specs}))
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            for item in self.collection.list_search_indexes(self.index):
                if item.get("status") == "FAILED":
                    raise VectorStoreError("Atlas Vector Search index build failed")
                existing = item.get("latestDefinition", {}).get("fields", [])
                by_path = {field.get("path"): field for field in existing}
                if any(any(by_path.get(spec["path"], {}).get(k) != v for k, v in spec.items()) for spec in specs):
                    raise ValueError("incompatible Atlas Vector Search index definition")
                if item.get("queryable"):
                    return
            time.sleep(0.25)
        raise TimeoutError("Atlas Vector Search index did not become queryable")

    def capabilities(self):
        return token_filter_capabilities("eq,in,contains-any,exists,and,or,not")

    def score_semantics(self):
        return VectorScoreSemantics.final_score(
            "mongodb-atlas.cosine", 0, 1, True, "vectorSearchScore", VectorScoreThresholdKind.NORMALIZED_RELEVANCE,
            VectorScoreThresholdExecution.ADAPTER_NORMALIZED)

    def upsert(self, records):
        writes = []
        for r in records:
            doc = {"_id": r.id, "embedding": checked_vector(r.vector, self.dimension),
                   "atlasTags": metadata_tokens(r.metadata), "payload": text_payload(r)}
            writes.append(ReplaceOne({"_id": r.id}, doc, upsert=True))
        if writes:
            self.collection.bulk_write(writes, ordered=True)
        return len(writes)

    def search(self, query_vector, resolved):
        require_cosine_options(resolved)
        arguments = {"index": self.index, "path": "embedding", "queryVector": checked_vector(query_vector, self.dimension),
                     "exact": True, "limit": resolved.candidate_limit}
        if resolved.filter:
            arguments["filter"] = _filter(resolved.filter)
        projection = {"payload": 1, "score": {"$meta": "vectorSearchScore"}}
        if resolved.diversification.requires_candidate_vectors():
            projection["embedding"] = 1
        pipeline = [{"$vectorSearch": arguments}, {"$project": projection}, {"$match": {"score": {"$gte": resolved.min_score}}}]
        with self.collection.aggregate(pipeline, maxTimeMS=max(1, int(resolved.timeout.total_seconds()*1000))) as cursor:
            hits = [text_hit(doc["payload"], doc["score"], doc.get("embedding")) for doc in cursor]
        return diversify(hits, resolved.top_k, resolved.diversification)

    def delete(self, ids):
        return self.collection.delete_many({"_id": {"$in": list(ids)}}).deleted_count if ids else 0

    def close(self):
        """The caller owns the MongoClient used by the injected collection."""
