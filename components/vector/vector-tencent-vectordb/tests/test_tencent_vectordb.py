import json
import os

import httpx
import pytest

from atlas_richie.testing.vector_stores import assert_eventually_consistent_text_store
from atlas_richie.vector_core import VectorQueryRequest, VectorQueryResolver, VectorRecord
from atlas_richie.vector_core.engine import VectorCapabilityMismatchError
from atlas_richie.vector_core.filters import and_, contains_any, eq, range_
from atlas_richie.vector_core.payload import predicate_tokens
from atlas_richie.vector_tencent_vectordb import TencentVectorDBStore


def test_tencent_document_protocol_filter_threshold_and_affected_counts():
    tenant, group = eq("tenant", 7), contains_any("groups", ["ops"])
    docs = []

    def handler(request):
        assert request.headers["Authorization"] == "Bearer account=test&api_key=example"
        body = json.loads(request.content)
        assert body["database"] == "db" and body["collection"] == "example"
        if request.url.path == "/document/upsert":
            docs.extend(body["documents"])
            assert set(predicate_tokens(tenant) + predicate_tokens(group)) <= set(docs[0]["atlas_tags"])
            result = {"affectedCount": len(body["documents"])}
        elif request.url.path == "/document/search":
            query = body["search"]
            a, b = predicate_tokens(tenant)[0], predicate_tokens(group)[0]
            assert query["filter"] == f'(atlas_tags include ("{a}") and atlas_tags include ("{b}"))'
            assert query["vectors"] == [[1., 0.]] and query["limit"] == 1
            assert query["retrieveVector"] is False and query["outputFields"] == ["atlas_payload"]
            result = {"documents": [[{**docs[0], "score": 0}]]}
        else:
            assert request.url.path == "/document/delete" and body["query"] == {"documentIds": ["a", "missing"]}
            result = {"affectedCount": 1}
        return httpx.Response(200, json={"code": 0, **result})

    store = TencentVectorDBStore("https://tencent.invalid", "db", "example", 2, account="test", api_key="example",
                                 transport=httpx.MockTransport(handler))
    try:
        assert store.upsert([VectorRecord.text("idx", "text", id="a", vector=(0, 1),
                                               metadata={"tenant": 7, "groups": ["ops"]})]) == 1
        resolver = VectorQueryResolver()
        for threshold, scores in ((.5, [.5]), (.6, [])):
            query = resolver.resolve(VectorQueryRequest("t", filter=and_(tenant, group),
                                     top_k=1, candidate_limit=1, min_score=threshold))
            assert [hit.score for hit in store.search((1, 0), query)] == scores
        with pytest.raises(VectorCapabilityMismatchError):
            store.search((1, 0), resolver.resolve(VectorQueryRequest("t", filter=range_("tenant", 0))))
        assert store.delete(["a", "missing", "a"]) == 1
    finally:
        store.close()


@pytest.mark.integration
def test_provisioned_tencent_vectordb():
    coll = os.getenv("ATLAS_RICHIE_TENCENT_VECTORDB_TEST_COLLECTION")
    if not coll:
        pytest.skip("ATLAS_RICHIE_TENCENT_VECTORDB_TEST_COLLECTION is unset")
    store = TencentVectorDBStore(os.environ["ATLAS_RICHIE_TENCENT_VECTORDB_URL"],
                                 os.environ["ATLAS_RICHIE_TENCENT_VECTORDB_DATABASE"], coll, 2,
                                 account=os.environ["ATLAS_RICHIE_TENCENT_VECTORDB_ACCOUNT"],
                                 api_key=os.environ["ATLAS_RICHIE_TENCENT_VECTORDB_API_KEY"])
    try:
        assert_eventually_consistent_text_store(store)
    finally:
        store.close()
