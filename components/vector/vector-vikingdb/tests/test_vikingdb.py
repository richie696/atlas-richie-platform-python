import json
import os

import httpx
import pytest

from atlas_richie.testing.vector_stores import assert_eventually_consistent_text_store
from atlas_richie.vector_core import VectorDiversificationOptions, VectorQueryRequest, VectorQueryResolver, VectorRecord
from atlas_richie.vector_core.engine import VectorStoreError
from atlas_richie.vector_core.filters import and_, contains_any, eq, not_
from atlas_richie.vector_core.payload import predicate_tokens
from atlas_richie.vector_vikingdb import VikingDBStore


def test_v2_envelopes_prefilter_vectors_and_delete():
    tenant = eq("tenant", 7)
    group = contains_any("groups", ["ops"])
    writes = []

    def handler(request):
        assert request.headers["Authorization"] == "Bearer example"
        body = json.loads(request.content)
        assert body["collection_name"] == "example"
        path = request.url.path.removeprefix("/api/vikingdb/data/")
        if path == "upsert":
            writes.extend(body["data"])
            assert set(predicate_tokens(group)) <= set(writes[0]["atlas_tags"])
            result = {}
        elif path == "search/vector":
            assert body["filter"] == {"op": "or", "conds": [
                {"op": "must_not", "field": "atlas_tags", "conds": predicate_tokens(tenant)},
                {"op": "must_not", "field": "atlas_tags", "conds": predicate_tokens(group)}]}
            assert body["index_name"] == "cosine" and body["limit"] == 1
            assert body["output_fields"] == ["atlas_payload", "atlas_vector"]
            result = {"data": [{"fields": writes[0], "score": 0}]}
        elif path == "fetch_in_collection":
            assert body["ids"] == ["a", "missing"]
            result = {"fetch": [{"id": "a"}], "ids_not_exist": ["missing"]}
        else:
            assert path == "delete" and body["ids"] == ["a", "missing"]
            result = {}
        return httpx.Response(200, json={"code": "Success", "result": result})

    store = VikingDBStore("https://viking.invalid", "example", "cosine", 2, api_key="example",
                          transport=httpx.MockTransport(handler))
    try:
        assert store.upsert([VectorRecord.text("idx", "text", id="a", vector=(0, 1),
                                               metadata={"tenant": 3, "groups": ["ops"]})]) == 1
        query = VectorQueryResolver().resolve(VectorQueryRequest(
            "t", filter=not_(and_(tenant, group)), top_k=1, candidate_limit=1,
            diversification=VectorDiversificationOptions(include_vectors=True)))
        hit, = store.search((1, 0), query)
        assert (hit.id, hit.vector, hit.score) == ("a", (0., 1.), .5)
        assert store.delete(["a", "missing", "a"]) == 1
    finally:
        store.close()


def test_provider_failure_rejects_write():
    transport = httpx.MockTransport(lambda _: httpx.Response(200, json={"code": "Unauthorized"}))
    store = VikingDBStore("https://viking.invalid", "example", "cosine", 2, api_key="example", transport=transport)
    try:
        with pytest.raises(VectorStoreError, match="Unauthorized"):
            store.upsert([VectorRecord.text("idx", "test", vector=(0, 1))])
    finally:
        store.close()


@pytest.mark.integration
def test_provisioned_vikingdb():
    coll = os.getenv("ATLAS_RICHIE_VIKINGDB_TEST_COLLECTION")
    if not coll:
        pytest.skip("ATLAS_RICHIE_VIKINGDB_TEST_COLLECTION is unset")
    store = VikingDBStore(os.environ["ATLAS_RICHIE_VIKINGDB_URL"], coll, os.environ["ATLAS_RICHIE_VIKINGDB_INDEX"],
                          2, api_key=os.environ["ATLAS_RICHIE_VIKINGDB_API_KEY"])
    try:
        assert_eventually_consistent_text_store(store)
    finally:
        store.close()
