# atlas-richie-vector-vikingdb

Use `VikingDBStore(url, collection, index, dimension, api_key=...)` with the
regional VikingDB v2 data-plane endpoint. Provision a dedicated collection
with string primary key `id`, dense field `vector`, string list `atlas_tags`,
and retrievable strings `atlas_payload` and `atlas_vector`. Create a COSINE
index over `vector` with a scalar index on `atlas_tags`. The adapter saves the
original candidate vector in `atlas_vector` because search projects scalar
fields. It requests this field only when the caller needs vectors. Call
`close()` to release the HTTP connection.

Native must/must_not and and/or predicates implement equality, scalar IN,
list overlap, field existence and nested boolean expressions before recall.
Numeric ranges raise a capability error. Final relevance is
`(1 + cosine_similarity) / 2`. Batch writes use the 100-row v2 limit. Delete
returns the number observed immediately before deleting every requested key.
Concurrent writers can affect this count.

Run the package's pytest suite for HTTP contract checks. The opt-in integration
test uses a pre-provisioned two-dimensional test collection. Set
`ATLAS_RICHIE_VIKINGDB_URL`, `ATLAS_RICHIE_VIKINGDB_TEST_COLLECTION`,
`ATLAS_RICHIE_VIKINGDB_INDEX` and `ATLAS_RICHIE_VIKINGDB_API_KEY`.
The test writes disposable IDs and removes them after verifying ACLs, scores,
candidate vectors and updates.

[VikingDB v2 search](https://docs.volcengine.com/docs/vector-database-vikingdb/vector-retrieval-search-by-vector?lang=zh) ·
[Common filter parameters](https://docs.volcengine.com/docs/vector-database-vikingdb/retrieve-common-parameters?lang=zh)
