import os
from uuid import uuid4

from neo4j import GraphDatabase
import pytest
from atlas_richie.testing.vector_stores import assert_text_store_contract

from atlas_richie.vector_neo4j import Neo4jStore


@pytest.fixture
def store():
    url = os.getenv("ATLAS_RICHIE_NEO4J_URL")
    if not url:
        pytest.skip("ATLAS_RICHIE_NEO4J_URL is unset")
    name = "atlas_it_" + uuid4().hex
    user = os.getenv("ATLAS_RICHIE_NEO4J_USER")
    auth = (user, os.environ["ATLAS_RICHIE_NEO4J_PASSWORD"]) if user else None
    with GraphDatabase.driver(url, auth=auth) as driver:
        store = Neo4jStore(driver, name, 2)
        try:
            store.ensure_index()
            yield store
        finally:
            driver.execute_query(f"MATCH (n:{name}) DELETE n", database_="neo4j")
            driver.execute_query(f"DROP CONSTRAINT atlas_{name}_id IF EXISTS", database_="neo4j")


def test_lifecycle_and_acl_before_top_k(store):
    store.ensure_index()
    assert_text_store_contract(store)
