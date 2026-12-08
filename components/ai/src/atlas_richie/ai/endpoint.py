"""Model endpoints and bounded per-endpoint credential leases."""

import math
from collections import deque
from collections.abc import Mapping, Sequence
from contextlib import ExitStack, closing, contextmanager, nullcontext
from dataclasses import dataclass, field
from itertools import chain
from threading import Condition
from time import monotonic

from atlas_richie.http import HttpClient, HttpRequest, HttpStatusError, HttpTimeout, MultipartPart


class CredentialUnavailable(TimeoutError):
    """No credential was available before the configured deadline."""


@dataclass(frozen=True, slots=True)
class CredentialScope:
    account: str
    tenant_id: int | None = None

    def __post_init__(self):
        if not self.account.strip():
            raise ValueError("credential account must be nonempty")


class ApiKeyPool:
    def __init__(self, keys: Sequence[str], *, wait_timeout: float = 1, cooldown: float = 30,
                 scope: CredentialScope | None = None):
        if isinstance(keys, str) or not keys or any(not isinstance(k, str) or not k.strip() for k in keys):
            raise ValueError("expected a nonempty sequence of credentials")
        if len(keys) != len(set(keys)):
            raise ValueError("credentials must be distinct")
        if not math.isfinite(wait_timeout) or wait_timeout < 0 or not math.isfinite(cooldown) or cooldown <= 0:
            raise ValueError("expected a finite wait timeout and positive cooldown")
        self._scope = scope
        self._keys = tuple(keys)
        self._available = deque((index, 0.0) for index in range(len(keys)))
        self._condition = Condition()
        self._timeout = wait_timeout
        self._cooldown = cooldown

    @property
    def scope(self):
        return self._scope

    def __len__(self):
        return len(self._keys)

    def _take(self):
        deadline = monotonic() + self._timeout
        with self._condition:
            while True:
                now = monotonic()
                wake_at = deadline
                for slot in self._available:
                    index, ready = slot
                    if ready <= now:
                        self._available.remove(slot)
                        return index
                    wake_at = min(wake_at, ready)
                if now >= deadline:
                    raise CredentialUnavailable("model credential lease timed out")
                self._condition.wait(wake_at - now)

    @contextmanager
    def borrow(self):
        index = self._take()
        ready = 0.0
        try:
            yield self._keys[index]
        except HttpStatusError as exc:
            if exc.status_code == 429:
                ready = monotonic() + self._cooldown
            raise
        finally:
            with self._condition:
                self._available.append((index, ready))
                self._condition.notify_all()


class ScopedKeyPools:
    """Allocate independent leases and cooldowns per authenticated tenant and provider account."""

    def __init__(self, keys: Mapping[CredentialScope, Sequence[str]], **options):
        self._pools = {}
        seen = set()
        for scope, values in keys.items():
            if seen.intersection(values):
                raise ValueError("one credential cannot be registered in multiple scopes")
            self._pools[scope] = ApiKeyPool(values, scope=scope, **options)
            seen.update(values)

    def for_scope(self, scope: CredentialScope) -> ApiKeyPool:
        return self._pools[scope]


def check_model_scopes(endpoints, expected):
    for endpoint in endpoints:
        actual = endpoint.key_pool.scope if endpoint.key_pool is not None else None
        if actual != expected:
            raise ValueError("model credentials do not match the configured application scope")


@dataclass(frozen=True, slots=True)
class ModelEndpoint:
    base_url: str
    model: str
    api_key: str | None = field(default=None, repr=False)
    key_pool: ApiKeyPool | None = field(default=None, repr=False)
    timeout: HttpTimeout | None = None

    def __post_init__(self):
        if self.api_key is not None and self.key_pool is not None:
            raise ValueError("configure either a static credential or a pool")
        if self.timeout is not None and not isinstance(self.timeout, HttpTimeout):
            raise ValueError("timeout must be an HttpTimeout")

    def _request(self, resource, key, body, parts):
        url = f"{self.base_url.rstrip('/')}/{resource}"
        request = HttpRequest.post(url, headers={"Authorization": f"Bearer {key}"} if key else {})
        if parts is not None:
            request = request.with_multipart([MultipartPart("model", self.model.encode()), *parts])
        else:
            request = request.with_json({**body, "model": self.model})
        # A per-request budget replaces the whole client budget, so callers pass every phase they need.
        return request.with_timeout(self.timeout) if self.timeout is not None else request

    def request(self, resource: str, body: dict) -> HttpRequest:
        if self.key_pool is not None:
            raise ValueError("a pooled endpoint requires a managed call")
        return self._request(resource, self.api_key, body, None)

    @contextmanager
    def open(self, http: HttpClient, resource: str, *, body=None, parts=None, events=False):
        """Keep the credential until the response owner finishes or closes the stream."""
        rounds = len(self.key_pool) if self.key_pool is not None else 1
        for attempt in range(rounds):
            exposed = False
            try:
                with ExitStack() as stack:
                    lease = self.key_pool.borrow() if self.key_pool is not None else nullcontext(self.api_key)
                    key = stack.enter_context(lease)
                    request = self._request(resource, key, body, parts)
                    if events:
                        stream = stack.enter_context(closing(http.iter_sse(request)))
                        # Start the stream while a 429 can still rotate credentials safely.
                        first = next(stream, None)
                        result = chain((first,), stream) if first is not None else iter(())
                    else:
                        result = http.send(request).require_success()
                    exposed = True
                    yield result
                    return
            except HttpStatusError as exc:
                if exposed or exc.status_code != 429 or attempt + 1 == rounds:
                    raise


class ModelProtocolError(ValueError):
    """The configured endpoint returned a response outside the model contract."""
