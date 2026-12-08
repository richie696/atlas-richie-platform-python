import os
from uuid import uuid4

import httpx
import pytest
from atlas_richie.testing.vector_stores import assert_text_store_contract

from atlas_richie.vector_qdrant import QdrantStore


@pytest.fixture
def store():
    url = os.getenv("ATLAS_RICHIE_QDRANT_URL")
    if not url:
        pytest.skip("ATLAS_RICHIE_QDRANT_URL is unset")
    name = "atlas_it_" + uuid4().hex
    key = os.getenv("ATLAS_RICHIE_QDRANT_API_KEY")
    client = QdrantStore(url, name, 2, api_key=key)
    try:
        client.ensure_collection()
        yield client
    finally:
        client.close()
        res = httpx.delete(f"{url}/collections/{name}", headers={"api-key": key} if key else {})
        assert res.status_code in (200, 404)


def test_lifecycle_and_acl_before_top_k(store):
    store.ensure_collection()
    assert_text_store_contract(store, numeric_ranges=True)
