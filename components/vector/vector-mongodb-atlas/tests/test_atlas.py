import os
from uuid import uuid4

import pytest
from pymongo import MongoClient

from atlas_richie.testing.vector_stores import assert_eventually_consistent_text_store
from atlas_richie.vector_mongodb_atlas import AtlasVectorStore


@pytest.mark.integration
def test_atlas_acl():
    url = os.getenv("ATLAS_RICHIE_ATLAS_URL")
    if not url:
        pytest.skip("ATLAS_RICHIE_ATLAS_URL is unset")
    with MongoClient(url) as client:
        database = client[os.environ["ATLAS_RICHIE_ATLAS_TEST_DATABASE"]]
        coll = database.create_collection("atlas_it_" + uuid4().hex)
        try:
            store = AtlasVectorStore(coll, 2)
            store.ensure_index()
            store.ensure_index()
            assert_eventually_consistent_text_store(store)
        finally:
            database.drop_collection(coll.name)
