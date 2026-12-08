import asyncio
import os
from dataclasses import dataclass, field
from unittest.mock import Mock
from uuid import uuid4

import pytest

from atlas_richie.i18n import Dictionaries, MessageCatalog, use_locale


def test_locale_fallback_format_and_concurrent_tasks(tmp_path):
    (tmp_path / "en.json").write_text('{"hi":"Hi {}"}')
    (tmp_path / "zh-CN.json").write_text('{"hi":"你好 {}"}')
    messages = MessageCatalog.from_directory(tmp_path)
    async def resolve(locale):
        with use_locale(locale):
            await asyncio.sleep(0)
            return messages.get("hi", "Ada")
    async def run():
        return await asyncio.gather(resolve("en-US"), resolve("zh_CN"))
    assert asyncio.run(run()) == ["Hi Ada", "你好 Ada"]
    assert messages.get("hi", "Ada", locale="fr") == "你好 Ada"
    assert messages.get("unknown") == "unknown"


def test_dictionary_management_and_response_enrichment():
    ops, keys = Mock(), Mock()
    dictionaries = Dictionaries(ops, keys)
    dictionaries.add("x", {"en": "value"})
    ops.set.assert_called_with("platform:i18n:x", "en", "value")
    dictionaries.add_many({"x": {"en": "value"}})
    ops.set_all.assert_called_with("platform:i18n:x", {"en": "value"}, 604800000)
    ops.get_all.return_value = {"en": "value"}
    @dataclass
    class Item:
        name: str = field(metadata={"i18n": True})
    records = [Item("x"), Item("x")]
    records.append(records)
    response = {"success": True, "data": {"records": records}}
    assert dictionaries.enrich(response)["i18nDict"] == {"x": {"en": "value"}}
    assert "i18nDict" not in response
    ops.get_all.assert_called_once()
    dictionaries.delete("x")
    keys.remove_cache.assert_called_once_with("platform:i18n:x")


@pytest.mark.integration
def test_shared_dictionary_with_platform_redis():
    url = os.environ.get("ATLAS_RICHIE_CACHE_REDIS_URL")
    if not url:
        pytest.skip("set ATLAS_RICHIE_CACHE_REDIS_URL to test the Redis-backed dictionary")
    from redis import Redis
    from atlas_richie.cache_redis import RedisProviderRegistrar

    namespace = "i18n-it-" + uuid4().hex
    clients = [
        RedisProviderRegistrar(Redis.from_url(url, decode_responses=True), namespace=namespace, connection_string=url)
        for _ in range(2)
    ]
    writer, reader = [Dictionaries(client.field_ops(), client.key_ops()) for client in clients]
    try:
        writer.add_many({"status": {"en": "Ready", "zh-CN": "就绪"}})
        assert reader.get("status", "en") == "Ready"
        writer.add("status", {"en": "Available"})
        assert reader.get_all("status") == {"en": "Available", "zh-CN": "就绪"}
        writer.delete("status")
        assert reader.get("status", "en") == "status"
    finally:
        try:
            writer.delete("status")
        finally:
            for client in clients:
                client.close()
