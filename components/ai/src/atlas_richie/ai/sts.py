"""Issue short-lived voice or multimodal provider headers for an exact application scope."""

import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from time import time
from types import MappingProxyType


@dataclass(frozen=True, slots=True)
class StsScope:
    business: str
    vendor: str
    capability: str
    model: str
    endpoint: str
    auth_domain: str = "bearer"
    tenant_id: int | None = None

    def __post_init__(self):
        if not all(isinstance(value, str) and value.strip() for value in (
            self.business, self.vendor, self.capability, self.model, self.endpoint, self.auth_domain
        )):
            raise ValueError("STS scope fields must not be empty")


@dataclass(frozen=True, slots=True)
class IssuedHeaders:
    """Signer result. The provider supplies its own absolute expiry (Unix seconds)."""

    headers: Mapping[str, str] = field(repr=False)
    expires_at: float


@dataclass(frozen=True, slots=True)
class StsTicket:
    scope: StsScope
    issued_at: float
    expires_at: float
    provider_expires_at: float
    _headers: Mapping[str, str] = field(repr=False)
    _clock: Callable[[], float] = field(repr=False, compare=False)

    def headers_for(self, scope: StsScope) -> dict[str, str]:
        if scope != self.scope:
            raise PermissionError("STS ticket scope mismatch")
        if self._clock() >= self.expires_at:
            raise PermissionError("STS ticket expired")
        return dict(self._headers)


class VoiceStsService:
    """The host supplies authorized scopes and signers; credentials stay with the signer."""

    def __init__(
        self, signers: Mapping[StsScope, Callable[[StsScope, float, float], IssuedHeaders]], *,
        default_ttl: float = 300, clock: Callable[[], float] = time,
    ):
        if not math.isfinite(default_ttl) or default_ttl <= 0:
            raise ValueError("default STS lifetime must be finite and positive")
        self._signers = dict(signers)
        self._default_ttl = default_ttl
        self._clock = clock

    def issue(self, scope: StsScope, *, ttl: float | None = None) -> StsTicket:
        signer = self._signers.get(scope)
        if signer is None:
            raise LookupError("no STS signer registered for this scope")
        lifetime = self._default_ttl if ttl is None else ttl
        if not math.isfinite(lifetime) or lifetime <= 0:
            raise ValueError("STS lifetime must be finite and positive")
        issued_at = self._clock()
        try:
            signed = signer(scope, issued_at, lifetime)
            headers = dict(signed.headers)
            valid_headers = headers and all(
                isinstance(k, str) and k and isinstance(v, str) and v
                and not any(c in k or c in v for c in ("\r", "\n", "\0"))
                for k, v in headers.items()
            )
            if scope.auth_domain == "bearer":
                valid_headers = valid_headers and len(headers) == 1 and headers.get("Authorization", "").startswith("Bearer ")
                valid_headers = valid_headers and bool(headers["Authorization"][7:].strip())
            elif scope.auth_domain == "x-api-key":
                valid_headers = valid_headers and len(headers) == 1 and "x-api-key" in headers
            else:
                valid_headers = False
            if not valid_headers or not math.isfinite(signed.expires_at):
                raise ValueError
            expires_at = min(signed.expires_at, issued_at + lifetime)
            if expires_at <= max(issued_at, self._clock()):
                raise ValueError
        except Exception:
            # Provider exceptions may contain the signed request or credential material.
            raise RuntimeError("STS credential issuance failed") from None
        return StsTicket(scope, issued_at, expires_at, signed.expires_at, MappingProxyType(headers), self._clock)
