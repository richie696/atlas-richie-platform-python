import os
from uuid import uuid4

import weaviate
import pytest
from atlas_richie.testing.vector_stores import assert_text_store_contract

from atlas_richie.vector_weaviate import WeaviateStore


@pytest.fixture
def store():
    host = os.getenv("ATLAS_RICHIE_WEAVIATE_HOST")
    if not host:
        pytest.skip("ATLAS_RICHIE_WEAVIATE_HOST is unset")
    name = "AtlasIt" + uuid4().hex
    with weaviate.connect_to_local(host=host, port=int(os.getenv("ATLAS_RICHIE_WEAVIATE_HTTP_PORT", 8080)),
                                   grpc_port=int(os.getenv("ATLAS_RICHIE_WEAVIATE_GRPC_PORT", 50051))) as backend:
        client = WeaviateStore(backend, name, 2)
        try:
            client.ensure_collection()
            yield client
        finally:
            backend.collections.delete(name)


def test_lifecycle_and_acl_before_top_k(store):
    store.ensure_collection()
    assert_text_store_contract(store)
