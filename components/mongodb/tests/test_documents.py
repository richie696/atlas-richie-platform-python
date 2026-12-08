import os
from uuid import uuid4

import pytest
from pymongo import MongoClient
from pymongo.errors import DuplicateKeyError

from atlas_richie.mongodb import DocumentRepository


def test_tenant_audit_pagination_transaction_and_delete():
    uri = os.getenv("ATLAS_MONGO_TEST_URI")
    if not uri:
        pytest.skip("ATLAS_MONGO_TEST_URI is unset")
    with MongoClient(uri) as client:
        db = client["atlas_it_" + uuid4().hex]
        try:
            a = DocumentRepository(db.docs, tenant=lambda: 1, actor=lambda: "operator")
            b = DocumentRepository(db.docs, tenant=lambda: 2)
            a.ensure_index([("code", 1)], unique=True)
            ttl = a.ensure_index([("expiresAt", 1)], expireAfterSeconds=60)
            assert db.docs.index_information()[ttl]["key"] == [("expiresAt", 1)]
            assert db.docs.index_information()[ttl]["expireAfterSeconds"] == 60
            a.insert({"_id": "first", "code": "X"})
            b.insert({"_id": "other", "code": "X"})
            assert b.find_by_id("first") is None and not b.delete("first")
            with pytest.raises(DuplicateKeyError):
                a.insert({"code": "X"})
            with pytest.raises(ValueError):
                a.update("first", values={"tenantId": 2})
            with pytest.raises(RuntimeError):

                def rollback(session):
                    a.insert({"_id": "rolled", "code": "Y"}, session=session)
                    raise RuntimeError()

                a.transaction(rollback)
            assert a.find_by_id("rolled") is None
            a.transaction(
                lambda session: a.insert_many(
                    [{"code": "A"}, {"code": "B"}], session=session
                )
            )
            assert a.page(size=1, page=2, sort=[("code", 1)]).items[0]["code"] == "B"
            assert a.update("first", increments={"seen": 1})["updatedBy"] == "operator"
            assert a.update_many({"code": "X"}, values={"flagged": True}) == 1
            assert b.count({"flagged": True}) == 0
            with pytest.raises(ValueError):
                a.update_many({}, values={"flagged": True})
            assert a.delete("first") and not a.delete("first")
            assert db.docs.find_one({"_id": "first"})["deleted"]
            assert b.page().total == 1 and a.page().total == 2
        finally:
            client.drop_database(db.name)
