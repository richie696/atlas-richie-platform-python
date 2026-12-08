import os
from uuid import uuid4

import redis
import pytest
from atlas_richie.testing.vector_stores import assert_text_store_contract

from atlas_richie.vector_redis import RedisVectorStore


@pytest.fixture
def store():
    url = os.getenv("ATLAS_RICHIE_REDISEARCH_URL")
    if not url:
        pytest.skip("ATLAS_RICHIE_REDISEARCH_URL is unset")
    name = "atlas_it_" + uuid4().hex
    client = RedisVectorStore(url, name, 2)
    try:
        client.ensure_index()
        yield client
    finally:
        client.close()
        with redis.Redis.from_url(url) as admin:
            admin.execute_command("FT.DROPINDEX", name, "DD")



def test_lifecycle_and_acl_before_top_k(store):
    store.ensure_index()
    assert_text_store_contract(store)
