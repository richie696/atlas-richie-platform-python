import os
from time import monotonic, sleep
from uuid import uuid4

import pytest

from atlas_richie.messaging_core import DeliveryDeduplication, MemoryClaims, RedisClaims


@pytest.mark.parametrize("backend", ["memory", "redis"])
def test_expired_owner_cannot_complete_or_release_new_lease(backend):
    client = None
    prefix = "claims-it:" + uuid4().hex + ":"
    if backend == "redis":
        url = os.getenv("ATLAS_RICHIE_MESSAGING_REDIS_URL")
        if not url:
            pytest.skip("ATLAS_RICHIE_MESSAGING_REDIS_URL is unset")
        from redis import Redis
        client = Redis.from_url(url)
        store = RedisClaims(client, prefix)
    else:
        store = MemoryClaims()
    try:
        old = DeliveryDeduplication(store, lease=0.05).begin("example")
        policy = DeliveryDeduplication(store, lease=10)
        deadline = monotonic() + 3
        while (new := policy.begin("example")).state == "busy" and monotonic() < deadline:
            sleep(0.01)
        assert new.state == "acquired"
        with pytest.raises(RuntimeError, match="expired"):
            old.complete()
        old.release()
        assert policy.begin("example").state == "busy"
        new.complete()
        assert policy.begin("example").state == "completed"
    finally:
        if client is not None:
            for key in client.scan_iter(match=prefix + "*"):
                client.delete(key)
            client.close()
