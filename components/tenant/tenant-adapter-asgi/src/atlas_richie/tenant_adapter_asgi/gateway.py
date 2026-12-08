"""ASGI tenant gateway. Authentication and token invalidation belong to the issuer."""

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from time import time

from atlas_richie.tenant_core import TenantErrorCode

from . import ASGIApp, Receive, Scope, Send, send_denial

_IDENTITY_HEADERS = {b"x-rd-request-tenantid", b"x-tenant-id", b"x-tenant-assertion"}
_TOKEN = b"x-rd-request-apitoken"


@dataclass(frozen=True, slots=True)
class VerifiedAccessToken:
    """Claims returned only after the issuer authenticates the access token.

    Expirations are UTC epoch seconds. A non-tenant token carries no tenant ID.
    """

    expires_at: int
    tenant_id: int | None = None
    tenant_expires_at: int | None = None

    def __post_init__(self) -> None:
        if type(self.expires_at) is not int:
            raise ValueError("token expiry must be epoch seconds")
        if self.tenant_id is not None:
            if type(self.tenant_id) is not int or not 0 <= self.tenant_id < 2**63:
                raise ValueError("invalid tenant ID")
            if type(self.tenant_expires_at) is not int:
                raise ValueError("missing tenant expiry")
        elif self.tenant_expires_at is not None:
            raise ValueError("tenant expiry without a tenant ID")


class TenantGateway:
    def __init__(
        self, app: ASGIApp, *,
        verify: Callable[[str], Awaitable[VerifiedAccessToken | None]],
        notify_expired: Callable[[int], Awaitable[bool]],
        revoke: Callable[[str], Awaitable[None]],
        sign_assertion: Callable[[int, int], str] | None = None,
        assertion_ttl_seconds: int = 30,
        clock: Callable[[], float] = time,
    ) -> None:
        if assertion_ttl_seconds <= 0:
            raise ValueError("assertion TTL must be positive")
        self.app = app
        self.verify = verify
        self.notify_expired = notify_expired
        self.revoke = revoke
        self.sign_assertion = sign_assertion
        self.assertion_ttl_seconds = assertion_ttl_seconds
        self.clock = clock

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = scope.get("headers", [])
        tokens = [value.decode("latin1").strip() for key, value in headers if key.lower() == _TOKEN]
        if len(tokens) != 1 or tokens[0].lower() in {"", "null", "undefined"}:
            await send_denial(send, 401, TenantErrorCode.TENANT_AUTH_MISSING_TOKEN, "access token required")
            return
        token = tokens[0]
        claims = await self.verify(token)
        now = int(self.clock())
        if claims is None or claims.expires_at <= now:
            await send_denial(send, 401, TenantErrorCode.TENANT_AUTH_INVALID_FORMAT, "invalid access token")
            return
        forwarded = [(key, value) for key, value in headers if key.lower() not in _IDENTITY_HEADERS]
        if claims.tenant_id is not None:
            if claims.tenant_expires_at <= now:
                try:
                    if await self.notify_expired(claims.tenant_id):
                        await self.revoke(token)
                except Exception:
                    # Notification and revocation failures must still deny this request.
                    logging.getLogger(__name__).warning("tenant expiry callback failed for tenant %d", claims.tenant_id)
                await send_denial(send, 401, TenantErrorCode.TENANT_AUTH_EXPIRED, "tenant expired")
                return
            forwarded.append((b"x-rd-request-tenantid", str(claims.tenant_id).encode("ascii")))
            if self.sign_assertion is not None:
                expiry = min(claims.expires_at, claims.tenant_expires_at, now + self.assertion_ttl_seconds)
                assertion = self.sign_assertion(claims.tenant_id, expiry)
                forwarded.append((b"x-tenant-assertion", assertion.encode("ascii")))
        await self.app({**scope, "headers": forwarded}, receive, send)
