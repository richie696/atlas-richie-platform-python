"""ASGI request metadata scoped to the current task and outbound service origin."""

from contextlib import contextmanager
from contextvars import ContextVar
from types import MappingProxyType
from urllib.parse import urlsplit

_DEFAULT = frozenset(("x-request-id", "traceparent", "tracestate", "x-rd-request-language",
                      "x-rd-request-timezone", "x-rd-request-shopcode", "x-rd-request-time-format-pattern",
                      "x-rd-request-currency-format-pattern", "x-canary-id", "x-canary-version"))
_LOCAL = frozenset(("host", "connection", "content-type", "content-length", "transfer-encoding",
                    "proxy-authorization", "upgrade", "trailer", "te", "keep-alive"))
_current = ContextVar("atlas_microservice_headers", default=MappingProxyType({}))


def current_headers():
    return _current.get()


@contextmanager
def request_headers(headers, *, allowed=_DEFAULT):
    allowed = frozenset(h.lower() for h in allowed) - _LOCAL
    clean = {}
    for key, value in headers:
        key = key.lower()
        if key in allowed and key not in clean and not any(c in value for c in ("\r", "\n", "\0")):
            clean[key] = value
    token = _current.set(MappingProxyType(clean))
    try:
        yield
    finally:
        _current.reset(token)


class HeaderMiddleware:
    def __init__(self, app, *, allowed=_DEFAULT, response_headers=()):
        self.app = app
        self.allowed = frozenset(allowed)
        self.response_headers = frozenset(k.lower() for k in response_headers)
        if self.response_headers - _DEFAULT:
            raise ValueError("response echo requires a supported non-credential metadata field")

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = ((k.decode("latin-1"), v.decode("latin-1")) for k, v in scope.get("headers", ()))
        async def reply(message):
            if message["type"] == "http.response.start" and self.response_headers:
                pairs = list(message.get("headers", ()))
                existing = {k.lower() for k, _ in pairs}
                pairs.extend((k.encode("ascii"), v.encode("latin-1")) for k, v in current_headers().items()
                             if k in self.response_headers and k.encode("ascii") not in existing)
                message = {**message, "headers": pairs}
            await send(message)
        with request_headers(headers, allowed=self.allowed):
            await self.app(scope, receive, reply)


def _origin(url):
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.hostname or parts.username or parts.password:
        raise ValueError("expected an absolute HTTP(S) service URL")
    return parts.scheme, parts.hostname, parts.port or (443 if parts.scheme == "https" else 80)


class ServiceHeaders:
    def __init__(self, origins):
        self.origins = frozenset(_origin(origin) for origin in origins)

    def request_id(self, request):
        if _origin(request.url) in self.origins:
            return current_headers().get("x-request-id")
        return None

    def prepare(self, request):
        if _origin(request.url) not in self.origins:
            return request
        existing = {k.lower() for k in request.headers}
        return request.with_headers({k: v for k, v in current_headers().items() if k not in existing})

    def intercept(self, request, proceed):
        return proceed(self.prepare(request))


class AsyncServiceHeaders(ServiceHeaders):
    async def intercept(self, request, proceed):
        return await proceed(self.prepare(request))
