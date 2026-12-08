# atlas-richie-vector-dashvector

Use `DashVectorStore(url, collection, dimension, api_key=...)` with a dedicated
float collection using the cosine metric and the default partition. The store
calls DashVector's v1 data-plane HTTP API and owns its HTTP connection. Call
`close()` when finished.

Application IDs round-trip through the payload and map to SHA-256 document IDs.
DashVector accepts scalar fields. The adapter writes the complete JSON record
to `atlas_payload` and 16 string fields named `atlas_acl_0` through
`atlas_acl_15`. Schema-free collections accept these fields. Each metadata key
occupies one existence token, plus one token for its scalar value or each
distinct scalar list member. Upsert rejects a record exceeding 16 tokens
before sending the batch. Replacing a document clears unused slots.

Equality, scalar IN, list overlap, field existence and boolean composition
run before ranking. Numeric ranges raise a capability error. Final relevance
is `1 - cosine_distance / 2`. The maximum candidate count is 1024.
Data is eventually consistent. Delete sends every requested key and reports the
number observed immediately before deletion. Concurrent writes or index lag
can affect that count.

Run the package's pytest suite for HTTP contract checks. The opt-in integration
test uses a pre-provisioned two-dimensional test collection. Set
`ATLAS_RICHIE_DASHVECTOR_URL`, `ATLAS_RICHIE_DASHVECTOR_TEST_COLLECTION` and
`ATLAS_RICHIE_DASHVECTOR_API_KEY`. It writes disposable IDs and removes them
after verifying ACLs, scores, candidate vectors and updates.

[DashVector search API](https://help.aliyun.com/en/document_detail/2510319.html) ·
[Filtered retrieval](https://help.aliyun.com/en/document_detail/2513006.html)
