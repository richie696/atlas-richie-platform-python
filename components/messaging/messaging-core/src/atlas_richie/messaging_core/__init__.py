"""Transport-independent message delivery, republishing and consumer idempotency."""

import base64
import hashlib
import heapq
import json
from dataclasses import dataclass, field, replace
from threading import Lock
from time import monotonic, time
from types import MappingProxyType
from uuid import uuid4


@dataclass(frozen=True)
class MessageEvent:
    topic: str
    body: bytes
    message_id: str = field(default_factory=lambda: uuid4().hex)
    sent_at_ms: int = field(default_factory=lambda: int(time()*1000))
    binder: str | None = None
    retry_count: int = 0
    content_class_name: str | None = None

    @classmethod
    def create(cls, topic, value, *, binder=None, content_class_name=None):
        return cls(topic, json.dumps(value, ensure_ascii=False, allow_nan=False).encode(),
                   binder=binder, content_class_name=content_class_name)

    def value(self):
        return json.loads(self.body)

    def encode(self):
        return json.dumps({"messageId":self.message_id, "topic":self.topic,
                           "content":base64.b64encode(self.body).decode(), "sendTime":self.sent_at_ms,
                           "retryCount":self.retry_count, "binderName":self.binder,
                           "contentClassName":self.content_class_name}, separators=(",", ":")).encode()

    @classmethod
    def decode(cls, data):
        raw = json.loads(data)
        if not isinstance(raw["messageId"], str) or not raw["messageId"] or not isinstance(raw["topic"], str) or not raw["topic"]:
            raise ValueError("invalid message identity")
        return cls(raw["topic"], base64.b64decode(raw["content"], validate=True), raw["messageId"],
                   int(raw["sendTime"]), raw.get("binderName"), int(raw.get("retryCount") or 0), raw.get("contentClassName"))


class MessagePublisher:
    def __init__(self, bindings, *, default, topics=None, envelope_topic_alias=False):
        self.bindings = MappingProxyType(dict(bindings))
        if default not in self.bindings:
            raise ValueError("default binder is unavailable")
        self.default = default
        self.topics = dict(topics or {})
        self.envelope_topic_alias = envelope_topic_alias

    def send(self, alias, value, *, binder=None, headers=None, delay_ms=0, content_class_name=None):
        topic = alias if self.envelope_topic_alias else self.topics.get(alias, alias)
        event = MessageEvent.create(topic, value, binder=binder or self.default, content_class_name=content_class_name)
        self._publish(event, headers, delay_ms)
        return event

    def _publish(self, event, headers, delay_ms):
        if delay_ms < 0:
            raise ValueError("negative delay")
        binding = self.bindings[event.binder or self.default]
        carrier = dict(headers or {})
        if delay_ms:
            carrier["x-delay"] = str(delay_ms)
        destination = self.topics.get(event.topic, event.topic) if self.envelope_topic_alias else event.topic
        binding(destination, event.encode(), carrier)

    def republish(self, event, *, headers=None, delay_ms=0):
        replay = replace(event, retry_count=event.retry_count+1)
        self._publish(replay, headers, delay_ms)
        return replay


@dataclass(frozen=True)
class CanaryPolicy:
    active_ids: frozenset[str]
    is_canary_instance: bool
    enabled: bool = True

    def accepts(self, headers):
        value = next((v for k,v in headers.items() if k.lower() == "x-canary-id"), None)
        return not self.enabled or (bool(value and value in self.active_ids) == self.is_canary_instance)


class MemoryClaims:
    def __init__(self):
        self._entries, self._expiry, self._lock = {}, [], Lock()

    def _expire(self, now):
        while self._expiry and self._expiry[0][0] <= now:
            expires_at, key, value = heapq.heappop(self._expiry)
            if self._entries.get(key) == (value, expires_at):
                del self._entries[key]

    def _store(self, key, value, expires_at):
        self._entries[key] = (value, expires_at)
        heapq.heappush(self._expiry, (expires_at, key, value))

    def begin(self, key, token, ttl):
        with self._lock:
            now = monotonic()
            self._expire(now)
            if entry := self._entries.get(key):
                return "completed" if entry[0] == "!done" else "busy"
            self._store(key, token, now + ttl)
            return "acquired"

    def acquire(self, key, token, ttl):
        return self.begin(key, token, ttl) == "acquired"

    def finish(self, key, token, ttl):
        with self._lock:
            now = monotonic()
            self._expire(now)
            entry = self._entries.get(key)
            if entry is None or entry[0] != token:
                return False
            self._store(key, "!done", now + ttl)
            return True

    def release(self, key, token):
        with self._lock:
            entry = self._entries.get(key)
            if entry is not None and entry[0] == token:
                del self._entries[key]


class RedisClaims:
    def __init__(self, client, prefix="atlas:messaging:"):
        self.client, self.prefix = client, prefix

    def acquire(self, key, token, ttl):
        return bool(self.client.set(self.prefix+key, token, nx=True, px=max(1,int(ttl*1000))))

    def release(self, key, token):
        script = "if redis.call('GET',KEYS[1])==ARGV[1] then return redis.call('DEL',KEYS[1]) else return 0 end"
        self.client.eval(script, 1, self.prefix+key, token)

    def begin(self, key, token, ttl):
        script = """
        local value = redis.call('GET', KEYS[1])
        if value == '!done' then return 2 end
        if value then return 1 end
        redis.call('SET', KEYS[1], ARGV[1], 'PX', ARGV[2])
        return 0
        """
        state = self.client.eval(script, 1, self.prefix + key, token, max(1, int(ttl * 1000)))
        return ("acquired", "busy", "completed")[state]

    def finish(self, key, token, ttl):
        script = """
        if redis.call('GET', KEYS[1]) ~= ARGV[1] then return 0 end
        redis.call('SET', KEYS[1], '!done', 'PX', ARGV[2])
        return 1
        """
        return bool(self.client.eval(script, 1, self.prefix + key, token, max(1, int(ttl * 1000))))


@dataclass(frozen=True)
class DeliveryClaim:
    store: object
    key: str
    token: str
    state: str
    retention: float

    def complete(self):
        if not self.store.finish(self.key, self.token, self.retention):
            raise RuntimeError("delivery processing lease expired before completion")

    def release(self):
        self.store.release(self.key, self.token)


class DeliveryDeduplication:
    """A processing lease followed by a completed marker written before broker acknowledgement."""

    def __init__(self, store, *, lease=120, retention=86400):
        if lease <= 0 or retention <= 0:
            raise ValueError("processing lease and completion retention must be positive")
        self.store, self.lease, self.retention = store, lease, retention

    def begin(self, *identity):
        key = "delivery:" + hashlib.sha256(json.dumps(identity).encode()).hexdigest()
        token = uuid4().hex
        state = self.store.begin(key, token, self.lease)
        return DeliveryClaim(self.store, key, token, state, self.retention)


class MessageHandler:
    def __init__(self, group, claims, *, ttl=86400, canary=None):
        if not group or ttl <= 0:
            raise ValueError("expected consumer group and positive claim lifetime")
        self.group, self.claims, self.ttl, self.canary = group, claims, ttl, canary

    def handle(self, event, headers, apply):
        if self.canary and not self.canary.accepts(headers):
            return "filtered"
        key = hashlib.sha256(json.dumps([self.group, event.topic, event.message_id]).encode()).hexdigest()
        token = uuid4().hex
        if not self.claims.acquire(key, token, self.ttl):
            return "duplicate"
        try:
            apply(event)
        except BaseException:
            self.claims.release(key, token)
            raise
        return "processed"
