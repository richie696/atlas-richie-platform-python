import os
from uuid import uuid4

import httpx
import pytest
from atlas_richie.testing.vector_stores import assert_text_store_contract

from atlas_richie.vector_milvus import MilvusStore


@pytest.fixture
def store():
    url = os.getenv("ATLAS_RICHIE_MILVUS_URL")
    if not url:
        pytest.skip("ATLAS_RICHIE_MILVUS_URL is unset")
    name = "atlas_it_" + uuid4().hex
    token = os.environ.get("ATLAS_RICHIE_MILVUS_TOKEN")
    client = MilvusStore(url, name, 2, token=token)
    try:
        client.ensure_collection()
        yield client
    finally:
        client.close()
        response = httpx.post(url + "/v2/vectordb/collections/drop", json={"collectionName": name},
                              headers={"Authorization": "Bearer " + token} if token else {})
        assert response.json()["code"] == 0


def test_lifecycle_and_acl_before_top_k(store):
    store.ensure_collection()
    assert_text_store_contract(store)
