"""Tests for the R-225 keyspace listener (Redis `notify-keyspace-events`).

The M3.A `RedisEventManager.subscribe_key_event` is already wired
correctly; this test class verifies the **end-to-end delivery**
of `__keyevent@<db>__:expired` and `:del` events on a Redis server
that has `notify-keyspace-events` enabled (the test Redis 8.8.0
running in this project has it on by default).

Coverage:
  - subscribe to `__keyevent@0__:expired` pattern, set a key with
    short TTL, wait for expiry, verify the listener fires
  - subscribe to `__keyevent@0__:del` pattern, delete a key,
    verify the listener fires
  - multiple listeners for the same pattern all fire
  - listener exception does not kill the pump
  - close() stops the pump (no more events after close)
"""

from __future__ import annotations

import os
import threading
import time
import uuid
from typing import Iterator

import pytest
import redis as redis_lib

from atlas_richie.cache_redis import (
    RedisProviderRegistrar,
)


REDIS_URL = os.environ.get(
    "ATLAS_RICHIE_CACHE_REDIS_URL",
    "redis://127.0.0.1:16379/0",
)


@pytest.fixture
def registrar() -> Iterator[RedisProviderRegistrar]:
    client = redis_lib.Redis.from_url(REDIS_URL, decode_responses=True)
    try:
        client.ping()
    except redis_lib.exceptions.RedisError as exc:
        pytest.skip(f"Redis not reachable at {REDIS_URL!r}: {exc}")
    namespace = f"R-225-E2E:{uuid.uuid4().hex[:8]}"
    reg = RedisProviderRegistrar(
        client, namespace=namespace, connection_string=REDIS_URL
    )
    try:
        yield reg
    finally:
        # The registrar.close() will stop all event subscriptions.
        reg.close()


class _Recorder:
    def __init__(self, physical_key: str):
        self.physical_key = physical_key
        self.event = threading.Event()

    def on_message(self, pattern, channel, data):
        if data == self.physical_key:
            self.event.set()


class TestKeyspaceEventListener:
    def test_expired_event_fires(self, registrar):
        key = "expiry"
        physical = registrar.backend.make_key(key)
        recorder = _Recorder(physical)
        registrar.event_ops().subscribe_key_event("__keyevent@0__:expired", recorder)
        registrar.value_ops().set_with_ttl(key, b"value", 50)
        # GET/EXISTS triggers lazy expiry even if the active sampler is busy.
        deadline = time.monotonic() + 3
        while not recorder.event.is_set() and time.monotonic() < deadline:
            registrar.backend.raw_client().exists(physical)
            recorder.event.wait(.015)
        assert recorder.event.is_set()

    def test_del_event_fires(self, registrar):
        key = "delete"
        recorder = _Recorder(registrar.backend.make_key(key))
        registrar.event_ops().subscribe_key_event("__keyevent@0__:del", recorder)
        registrar.value_ops().set(key, b"value")
        registrar.key_ops().remove_cache(key)
        assert recorder.event.wait(3)

    def test_multiple_listeners_fan_out(self, registrar):
        key = "fanout"
        observers = [_Recorder(registrar.backend.make_key(key)) for _ in range(2)]
        for observer in observers:
            registrar.event_ops().subscribe_key_event("__keyevent@0__:del", observer)
        registrar.value_ops().set(key, b"value")
        registrar.key_ops().remove_cache(key)
        assert all(observer.event.wait(3) for observer in observers)

    def test_listener_exception_does_not_kill_pump(self, registrar):
        first = registrar.backend.make_key("first")
        second = registrar.backend.make_key("second")
        received = []
        finished = threading.Event()

        class Listener:
            def on_message(self, pattern, channel, data):
                if data in (first, second):
                    received.append(data)
                    if data == first:
                        raise RuntimeError("listener failed")
                    finished.set()

        registrar.event_ops().subscribe_key_event("__keyevent@0__:del", Listener())
        for key in ("first", "second"):
            registrar.value_ops().set(key, b"value")
            registrar.key_ops().remove_cache(key)
        assert finished.wait(3)
        assert received == [first, second]

    def test_close_stops_pump(self, registrar):
        key = "after-close"
        manager = registrar.event_ops()
        observers = [_Recorder(registrar.backend.make_key(key)) for _ in range(2)]
        for observer in observers:
            manager.subscribe_key_event("__keyevent@0__:del", observer)
        manager.close()
        registrar.value_ops().set(key, b"value")
        registrar.key_ops().remove_cache(key)
        assert not any(observer.event.wait(.1) for observer in observers)
