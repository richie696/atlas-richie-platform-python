"""Weaviate v4 client adapter for dense retrieval over a dedicated collection."""

import json
import re
from uuid import NAMESPACE_URL, uuid5

from weaviate.classes.config import Configure, DataType, Property, Tokenization, VectorDistances
from weaviate.classes.data import DataObject
from weaviate.classes.query import Filter, MetadataQuery

from atlas_richie.vector_core import (
    VectorScoreSemantics, VectorScoreThresholdExecution, VectorScoreThresholdKind, VectorStoreId, diversify,
)
from atlas_richie.vector_core.engine import VectorStoreError
from atlas_richie.vector_core.filters import And, Not, Or
from atlas_richie.vector_core.payload import (
    checked_vector, metadata_tokens, predicate_tokens, require_cosine_options, text_hit, text_payload,
    token_filter_capabilities,
)


def _filter(node):
    match node:
        case And(filters=children):
            return Filter.all_of([_filter(child) for child in children])
        case Or(filters=children):
            return Filter.any_of([_filter(child) for child in children])
        case Not(filter=child):
            return Filter.not_(_filter(child))
        case _:
            return Filter.by_property("atlasTags").contains_any(predicate_tokens(node))


class WeaviateStore:
    def __init__(self, client, collection, dimension, *, store_id="weaviate", own_client=False):
        if not re.fullmatch(r"[A-Z][A-Za-z0-9_]*", collection) or dimension < 1:
            raise ValueError("expected a capitalized Weaviate collection and positive dimension")
        self.store_id = VectorStoreId(store_id)
        self._client = client
        self._own_client = own_client
        self.name = collection
        self.dimension = dimension
        self.collection = client.collections.use(collection)

    def ensure_collection(self):
        if not self._client.collections.exists(self.name):
            self._client.collections.create(
                self.name, description=f"atlas-richie dense cosine dimension {self.dimension}",
                vector_config=Configure.Vectors.self_provided(
                    vector_index_config=Configure.VectorIndex.hnsw(distance_metric=VectorDistances.COSINE)),
                properties=[
                    Property(name="atlasTags", data_type=DataType.TEXT_ARRAY, tokenization=Tokenization.FIELD),
                    Property(name="atlasPayload", data_type=DataType.TEXT, index_filterable=False, index_searchable=False),
                ])
        config = self.collection.config.get()
        props = {prop.name: prop for prop in config.properties}
        if (config.description != f"atlas-richie dense cosine dimension {self.dimension}"
                or "atlasTags" not in props or props["atlasTags"].tokenization != Tokenization.FIELD
                or "atlasPayload" not in props):
            raise ValueError("incompatible Weaviate collection")

    def capabilities(self):
        return token_filter_capabilities("eq,in,contains-any,exists,and,or,not")

    def score_semantics(self):
        return VectorScoreSemantics.final_score(
            "weaviate.cosine", 0, 1, True, "1-distance/2", VectorScoreThresholdKind.NORMALIZED_RELEVANCE,
            VectorScoreThresholdExecution.PROVIDER_PUSHED)

    def upsert(self, records):
        points = [DataObject(properties={"atlasPayload": json.dumps(text_payload(r), allow_nan=False),
                                         "atlasTags": metadata_tokens(r.metadata)},
                             uuid=uuid5(NAMESPACE_URL, r.id), vector=checked_vector(r.vector, self.dimension))
                  for r in records]
        if points and self.collection.data.insert_many(points).has_errors:
            raise VectorStoreError("Weaviate batch contained failed objects; retry the batch by stable ID")
        return len(points)

    def search(self, query_vector, resolved):
        require_cosine_options(resolved)
        vectors = resolved.diversification.requires_candidate_vectors()
        result = self.collection.query.near_vector(
            near_vector=checked_vector(query_vector, self.dimension), distance=2 * (1 - resolved.min_score),
            filters=_filter(resolved.filter) if resolved.filter else None, limit=resolved.candidate_limit,
            include_vector=vectors, return_properties=["atlasPayload"], return_metadata=MetadataQuery(distance=True))
        hits = [text_hit(json.loads(item.properties["atlasPayload"]), 1 - item.metadata.distance / 2,
                         item.vector["default"] if vectors else None) for item in result.objects]
        return diversify(hits, resolved.top_k, resolved.diversification)

    def delete(self, ids):
        keys = [str(uuid5(NAMESPACE_URL, key)) for key in dict.fromkeys(ids)]
        deleted = 0
        for start in range(0, len(keys), 100):
            result = self.collection.data.delete_many(where=Filter.by_id().contains_any(keys[start:start + 100]))
            if result.failed:
                raise VectorStoreError("Weaviate could not delete all matched objects")
            deleted += result.successful
        return deleted

    def close(self):
        if self._own_client:
            self._client.close()
