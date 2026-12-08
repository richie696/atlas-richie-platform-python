"""Exact, prefiltered cosine retrieval on a dedicated Neo4j node label."""

import json
import re

from atlas_richie.vector_core import (
    VectorScoreSemantics, VectorScoreThresholdExecution, VectorScoreThresholdKind, VectorStoreId, diversify,
)
from atlas_richie.vector_core.filters import And, Not, Or
from atlas_richie.vector_core.payload import (
    checked_vector, metadata_tokens, predicate_tokens, require_cosine_options, text_hit, text_payload,
    token_filter_capabilities,
)


def _predicate(node, params):
    match node:
        case And(filters=children):
            return "(" + " AND ".join(_predicate(c, params) for c in children) + ")"
        case Or(filters=children):
            return "(" + " OR ".join(_predicate(c, params) for c in children) + ")"
        case Not(filter=child):
            return "(NOT " + _predicate(child, params) + ")"
        case _:
            name = f"acl{len(params)}"
            params[name] = predicate_tokens(node)
            return f"any(t IN ${name} WHERE t IN n.atlasTags)"


class Neo4jStore:
    def __init__(self, driver, label, dimension, *, database="neo4j", store_id="neo4j", own_driver=False):
        if not re.fullmatch(r"[A-Za-z][A-Za-z_0-9]{0,126}", label) or dimension < 1:
            raise ValueError("invalid Neo4j label or dimension")
        self._driver = driver
        self._own_driver = own_driver
        self._label = label
        self.dimension = dimension
        self.database = database
        self.store_id = VectorStoreId(store_id)

    def ensure_index(self):
        self._driver.execute_query(
            f"CREATE CONSTRAINT atlas_{self._label}_id IF NOT EXISTS FOR (n:`{self._label}`) REQUIRE n.id IS UNIQUE",
            database_=self.database)

    def capabilities(self):
        return token_filter_capabilities("eq,in,contains-any,exists,and,or,not")

    def score_semantics(self):
        return VectorScoreSemantics.final_score(
            "neo4j.cosine", 0, 1, True, "vector.similarity.cosine", VectorScoreThresholdKind.NORMALIZED_RELEVANCE,
            VectorScoreThresholdExecution.PROVIDER_PUSHED)

    def upsert(self, records):
        rows = [dict(id=r.id, vector=checked_vector(r.vector, self.dimension), atlasTags=metadata_tokens(r.metadata),
                     payload=json.dumps(text_payload(r), allow_nan=False)) for r in records]
        if not rows:
            return 0
        self._driver.execute_query(f"UNWIND $rows AS row MERGE (n:`{self._label}` {{id: row.id}}) SET n += row",
                                   rows=rows, database_=self.database)
        return len(rows)

    def search(self, query_vector, resolved):
        from neo4j import Query
        require_cosine_options(resolved)
        params = {"vector": checked_vector(query_vector, self.dimension),
                  "limit": resolved.candidate_limit, "threshold": resolved.min_score}
        predicate = _predicate(resolved.filter, params) if resolved.filter else "true"
        include = resolved.diversification.requires_candidate_vectors()
        cypher = (f"MATCH (n:`{self._label}`) WHERE {predicate} "
                  "WITH n, vector.similarity.cosine(n.vector, $vector) AS score WHERE score >= $threshold "
                  f"RETURN n.payload AS payload, score{', n.vector AS vector' if include else ''} "
                  "ORDER BY score DESC, n.id LIMIT $limit")
        with self._driver.session(database=self.database) as session:
            result = session.run(Query(cypher, timeout=resolved.timeout.total_seconds()), params)
            hits = [text_hit(json.loads(row["payload"]), row["score"], row.get("vector")) for row in result]
        return diversify(hits, resolved.top_k, resolved.diversification)

    def delete(self, ids):
        result = self._driver.execute_query(f"MATCH (n:`{self._label}`) WHERE n.id IN $ids DELETE n",
                                            ids=list(ids), database_=self.database)
        return result.summary.counters.nodes_deleted

    def close(self):
        if self._own_driver:
            self._driver.close()
