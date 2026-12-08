# atlas-richie-vector-tencent-vectordb

Use `TencentVectorDBStore(url, database, collection, dimension, account=..., api_key=...)`
with a dedicated Tencent Cloud VectorDB collection. Provision a string `id`
primary key, a `vector` field indexed with COSINE, and a filter index on
`atlas_tags` with the array-of-string type. Keep `atlas_payload` as a
retrievable string containing the complete JSON record. The store owns its HTTP
connection. Call `close()` when finished.

The document API receives tenant/ACL predicates in the native search filter
before choosing candidates. It supports equality, scalar IN, list overlap,
field existence and boolean composition. Numeric ranges raise a capability
error. Final relevance is `(1 + cosine_similarity) / 2`. Upsert and delete
return the service-reported affected counts.

Run the package's pytest suite for HTTP contract checks. The opt-in integration
test uses a pre-provisioned two-dimensional test collection. Set
`ATLAS_RICHIE_TENCENT_VECTORDB_URL`, `ATLAS_RICHIE_TENCENT_VECTORDB_DATABASE`,
`ATLAS_RICHIE_TENCENT_VECTORDB_TEST_COLLECTION`, `ATLAS_RICHIE_TENCENT_VECTORDB_ACCOUNT`
and `ATLAS_RICHIE_TENCENT_VECTORDB_API_KEY`. The test writes disposable IDs
and removes them after verifying ACLs, scores, candidate vectors and updates.

[Tencent document search](https://cloud.tencent.com/document/product/1709/95123) ·
[Filter expressions](https://cloud.tencent.com/document/product/1709/112947)
