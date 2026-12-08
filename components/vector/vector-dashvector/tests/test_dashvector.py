from hashlib import sha256
import json
import os

import httpx
import pytest

from atlas_richie.testing.vector_stores import assert_eventually_consistent_text_store
from atlas_richie.vector_core import VectorQueryRequest, VectorQueryResolver, VectorRecord
from atlas_richie.vector_core.engine import VectorCapabilityMismatchError
from atlas_richie.vector_core.filters import and_, contains_any, eq, not_
from atlas_richie.vector_core.payload import predicate_tokens
from atlas_richie.vector_dashvector import DashVectorStore


def test_acl_slots_replacement_query_and_id_scoped_delete():
    record = VectorRecord.text("idx", "original", id="allowed,1", vector=(1, 0),
                               metadata={"tenant": 3, "teams": ["ops"]})
    key = sha256(b"allowed,1").hexdigest()
    tenant = eq("tenant", 3)
    membership = contains_any("teams", ["ops"])
    tenant_token, = predicate_tokens(tenant)
    member_token, = predicate_tokens(membership)
    writes = []
    deletes = []

    def handler(request):
        assert request.headers["dashvector-auth-token"] == "example"
        assert request.url.path.startswith("/v1/collections/example/")
        if request.url.path.endswith("docs/upsert"):
            doc, = json.loads(request.content)["docs"]
            assert doc["id"] == key
            writes.append(doc)
            result = {}
        elif request.url.path.endswith("query"):
            body = json.loads(request.content)
            condition = body["filter"]
            assert all(f"atlas_acl_{i} = '{tenant_token}'" in condition for i in range(16))
            assert all(f"atlas_acl_{i} != '{member_token}'" in condition for i in range(16))
            assert body["topk"] == 1 and body["output_fields"] == ["atlas_payload"]
            result = {"output": [{"score": 1., "fields": writes[-1]["fields"]}]}
        elif request.method == "GET":
            assert request.url.params["ids"].split(",")[0] == key
            result = {"output": {key: {"id": key}}}
        else:
            assert request.method == "DELETE"
            deletes.append(json.loads(request.content)["ids"])
            result = {}
        return httpx.Response(200, json={"code": 0, **result})

    store = DashVectorStore("https://dash.invalid", "example", 2, api_key="example",
                            transport=httpx.MockTransport(handler))
    try:
        assert store.upsert([record]) == 1
        assert member_token in writes[0]["fields"].values()
        assert store.upsert([VectorRecord.text("idx", "replacement", id=record.id, vector=(0, 1),
                                              metadata={"tenant": 3})]) == 1
        assert member_token not in writes[1]["fields"].values()
        assert writes[0]["fields"].keys() == writes[1]["fields"].keys()
        query = VectorQueryResolver().resolve(VectorQueryRequest(
            "test", filter=and_(tenant, not_(membership)), top_k=1, candidate_limit=1))
        hit, = store.search((1, 0), query)
        assert (hit.id, hit.content, hit.score) == (record.id, "replacement", .5)
        assert store.delete([record.id, record.id, "absent"]) == 1
        assert deletes == [[key, sha256(b"absent").hexdigest()]]
        assert store.delete([]) == 0
        with pytest.raises(VectorCapabilityMismatchError):
            store.upsert([VectorRecord.text("idx", "too many", vector=(1, 0), metadata={"teams": list(range(17))})])
    finally:
        store.close()


@pytest.mark.integration
def test_provisioned_dashvector():
    coll = os.getenv("ATLAS_RICHIE_DASHVECTOR_TEST_COLLECTION")
    if not coll:
        pytest.skip("ATLAS_RICHIE_DASHVECTOR_TEST_COLLECTION is unset")
    store = DashVectorStore(os.environ["ATLAS_RICHIE_DASHVECTOR_URL"], coll, 2,
                            api_key=os.environ["ATLAS_RICHIE_DASHVECTOR_API_KEY"])
    try:
        assert_eventually_consistent_text_store(store)
    finally:
        store.close()


def test_native_comparison_expression_respects_types_and_absent_fields():
    import sqlite3

    from atlas_richie.vector_core.filters import exists, in_, or_
    from atlas_richie.vector_dashvector import _fields, _predicate

    records = [
        ("visible", {"tenant": 1, "teams": ["ops"], "optional": None}),
        ("wrong_types", {"tenant": [1], "teams": "ops"}),
        ("other", {"tenant": 2, "teams": ["ops"]}),
    ]
    with sqlite3.connect(":memory:") as db:
        rows = []
        for key, metadata in records:
            row = _fields(VectorRecord.text("idx", key, vector=(1, 0), metadata=metadata))
            rows.append({"id": key, **row})
        columns = list(rows[0])
        db.execute("CREATE TABLE documents (" + ", ".join(name + " TEXT" for name in columns) + ")")
        db.executemany("INSERT INTO documents VALUES (" + ", ".join(":" + name for name in columns) + ")", rows)
        acl = and_(eq("tenant", 1), contains_any("teams", ["ops"]))
        for predicate, expected in [
            (acl, {"visible"}),
            (and_(in_("tenant", [1]), exists("optional")), {"visible"}),
            (not_(or_(eq("tenant", 1), exists("optional"))), {"wrong_types", "other"}),
        ]:
            matched = db.execute("SELECT id FROM documents WHERE " + _predicate(predicate)).fetchall()
            assert {key for key, in matched} == expected
