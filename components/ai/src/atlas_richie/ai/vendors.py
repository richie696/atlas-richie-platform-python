"""Provider token exchange and request-bound authentication using explicit credentials."""

import hashlib
import hmac
import math
from collections.abc import Callable
from datetime import UTC, datetime
from time import time
from urllib.parse import urlsplit

from atlas_richie.http import HttpClient, HttpClientOptions, HttpRequest, HttpTimeout

from .sts import IssuedHeaders, StsScope


class DashScopeTokenIssuer:
    """Exchange a server-held key for a temporary Model Studio token at the configured workspace."""

    def __init__(self, scope: StsScope, exchange_url: str, master_key: Callable[[], str], *,
                 timeout: HttpTimeout | None = None):
        target = urlsplit(exchange_url)
        local = target.hostname in {"127.0.0.1", "::1"} and target.scheme == "http"
        official = target.scheme == "https" and target.hostname is not None and (
            target.hostname in {"dashscope.aliyuncs.com", "dashscope-intl.aliyuncs.com"}
            or target.hostname.endswith(".maas.aliyuncs.com")
        )
        if (not (local or official) or target.username is not None or target.password is not None
                or target.query or target.fragment or target.path != "/api/v1/tokens"):
            raise ValueError("invalid DashScope token exchange URL")
        if scope.vendor != "dashscope" or scope.auth_domain != "bearer":
            raise ValueError("expected a DashScope bearer scope")
        if timeout is not None and not isinstance(timeout, HttpTimeout):
            raise ValueError("timeout must be an HttpTimeout")
        self._scope, self._exchange_url, self._master_key = scope, exchange_url, master_key
        self._timeout = timeout

    def __call__(self, scope: StsScope, issued_at: float, ttl: float) -> IssuedHeaders:
        if scope != self._scope:
            raise PermissionError("DashScope exchange scope mismatch")
        seconds = min(1800, math.floor(ttl))
        if seconds < 1:
            raise ValueError("DashScope requires a lifetime of at least one second")
        master = self._master_key()
        if not isinstance(master, str) or not master.strip():
            raise ValueError("DashScope server credential is unavailable")
        request = HttpRequest.post(self._exchange_url, headers={"Authorization": f"Bearer {master}"})
        request = request.with_query_param("expire_in_seconds", str(seconds))
        # The component-owned default HTTP client does not follow redirects.
        options = HttpClientOptions(timeout=self._timeout) if self._timeout is not None else None
        with HttpClient(options) as http:
            result = http.send(request).require_success().json()
        token = result.get("token") if isinstance(result, dict) else None
        if not isinstance(token, str) or not token.startswith("st-") or len(token) <= 3 or master in token:
            raise ValueError("invalid temporary token returned by DashScope")
        expiry = result.get("expires_at")
        if type(expiry) not in (int, float) or not math.isfinite(expiry) or expiry <= issued_at:
            raise ValueError("invalid temporary token expiry returned by DashScope")
        return IssuedHeaders({"Authorization": f"Bearer {token}"}, expiry)


class TencentTc3Signer:
    """Build a signed POST for one configured Tencent service, action, region and API version."""

    def __init__(self, *, service: str, action: str, version: str, region: str, secret_id: str,
                 secret_key: Callable[[], str], clock: Callable[[], float] = time):
        if not service.isascii() or not service.isalnum() or not service.islower():
            raise ValueError("expected a lowercase Tencent service name")
        self._service, self._action, self._version, self._region = service, action, version, region
        self._secret_id, self._secret_key, self._clock = secret_id, secret_key, clock

    def signed_request(self, body: bytes) -> HttpRequest:
        host = self._service + ".tencentcloudapi.com"
        timestamp = int(self._clock())
        date = datetime.fromtimestamp(timestamp, UTC).strftime("%Y-%m-%d")
        media = "application/json; charset=utf-8"
        signed = "content-type;host;x-tc-action"
        canonical = (f"POST\n/\n\ncontent-type:{media}\nhost:{host}\nx-tc-action:{self._action.lower()}\n\n"
                     f"{signed}\n{hashlib.sha256(body).hexdigest()}")
        scope = f"{date}/{self._service}/tc3_request"
        algorithm = "TC3-HMAC-SHA256"
        message = f"{algorithm}\n{timestamp}\n{scope}\n{hashlib.sha256(canonical.encode()).hexdigest()}"
        key = ("TC3" + self._secret_key()).encode()
        for component in (date, self._service, "tc3_request"):
            key = hmac.digest(key, component.encode(), "sha256")
        signature = hmac.new(key, message.encode(), hashlib.sha256).hexdigest()
        headers = {
            "Authorization": f"{algorithm} Credential={self._secret_id}/{scope}, SignedHeaders={signed}, Signature={signature}",
            "Host": host, "X-TC-Action": self._action, "X-TC-Version": self._version, "X-TC-Region": self._region,
            "X-TC-Timestamp": str(timestamp),
        }
        return HttpRequest.post("https://" + host, headers=headers).with_content(body, media_type=media)
